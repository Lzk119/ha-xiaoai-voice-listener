"""Xiaomi MiNA (XiaoAI) cloud client: login, device list, conversations."""
from __future__ import annotations

import base64
import hashlib
import json
import hashlib as _hashlib
import hmac
import logging
import os
import random
import string
import time
from urllib import parse

_LOGGER = logging.getLogger(__name__)

UA_TEMPLATE = ("Android-7.1.1-1.0.0-ONEPLUS A3010-136-%s "
               "APP/xiaomi.smarthome APPV/62830")
CONVERSATION_API = (
    "https://userprofile.mina.mi.com/device_profile/v2/conversation"
    "?source=dialogu&hardware={hardware}&timestamp={timestamp}&limit=3"
)


class XiaoaiAuthError(Exception):
    pass


class XiaoaiNeedVerify(XiaoaiAuthError):
    """Xiaomi identity verification required (SMS/email ticket)."""

    def __init__(self, url, sid):
        super().__init__(f"need_verify sid={sid}")
        self.url = url
        self.sid = sid


def _random(length):
    return "".join(random.sample(string.ascii_letters + string.digits, length))


class XiaoaiClient:
    def __init__(self, session, username, password):
        self.session = session
        self.username = username
        self.password = password
        self.device_id = hashlib.md5(username.encode()).hexdigest()[:16].upper()
        self.user_id = None
        self.cuser_id = None
        self.pass_token = None
        self.service_token = None
        self._sid_tokens = {}  # sid -> (ssecurity, serviceToken)
        self._account_cookies = {}
        self._identity_session = ""
        self._identity_flag = None
        self.ua = UA_TEMPLATE % self.device_id

    async def _service_login(self, uri, data=None):
        cookies = {"sdkVersion": "3.8.6", "deviceId": self.device_id,
                   **self._account_cookies}
        if self.pass_token:
            cookies["passToken"] = self.pass_token
        if self.user_id:
            cookies["userId"] = str(self.user_id)
        async with self.session.request(
            "GET" if data is None else "POST",
            "https://account.xiaomi.com/pass/" + uri,
            data=data, cookies=cookies,
            headers={"User-Agent": self.ua},
        ) as resp:
            raw = await resp.read()
            for cookie in resp.cookies.values():
                self._account_cookies[cookie.key] = cookie.value
        text = raw.decode(errors="ignore")
        if text.startswith("&&&START&&&"):
            text = text[11:]
        result = json.loads(text)
        # Warning level on failure so it shows in the HA log UI without
        # enabling debug logging. Never logs credentials or tokens.
        log = _LOGGER.debug if result.get("code") == 0 else _LOGGER.warning
        log("xiaoai_listener serviceLogin %s code=%s desc=%s",
            uri, result.get("code"), result.get("desc"))
        return result

    async def login(self, sid="micoapi", _retry=True):
        resp = await self._service_login(f"serviceLogin?sid={sid}&_json=true")
        if resp.get("code") != 0:
            data = {
                "qs": resp["qs"], "sid": resp["sid"],
                "_sign": resp["_sign"], "callback": resp["callback"],
                "user": self.username,
                "hash": hashlib.md5(self.password.encode()).hexdigest().upper(),
            }
            resp = await self._service_login(
                "serviceLoginAuth2?_json=true", data)
            if resp.get("code") != 0 or not resp.get("location"):
                if resp.get("notificationUrl"):
                    raise XiaoaiNeedVerify(resp["notificationUrl"], sid)
                if resp.get("captchaUrl"):
                    raise XiaoaiAuthError("need_captcha")
                raise XiaoaiAuthError(
                    f"login failed code={resp.get('code')} "
                    f"desc={resp.get('desc')}")
        self.user_id = resp.get("userId") or self.user_id
        self.cuser_id = resp.get("cUserId") or self.cuser_id
        self.pass_token = resp.get("passToken") or self.pass_token
        if not resp.get("location"):
            # After identity verify, serviceLogin may return ssecurity
            # with no redirect; token was set by the verify redirect.
            existing = self._sid_tokens.get(sid, (None, None))[1]
            if resp.get("ssecurity") and existing:
                self._sid_tokens[sid] = (resp["ssecurity"], existing)
                if sid == "micoapi":
                    self.service_token = existing
                return self._sid_tokens[sid]
            raise XiaoaiAuthError(
                f"login no location code={resp.get('code')} "
                f"desc={resp.get('desc')}")
        location = resp["location"]
        if sid != "xiaomiio":
            nsec = f"nonce={resp.get('nonce')}&{resp.get('ssecurity')}"
            client_sign = base64.b64encode(
                hashlib.sha1(nsec.encode()).digest()).decode()
            location += "&clientSign=" + parse.quote(client_sign)
        async with self.session.get(
            location,
            headers={"User-Agent": self.ua},
        ) as r:
            token = None
            cookie_keys = [c.key for c in r.cookies.values()]
            for hist in r.history:
                cookie_keys += [c.key for c in hist.cookies.values()]
                for cookie in hist.cookies.values():
                    if cookie.key == "serviceToken":
                        token = cookie.value
            for cookie in r.cookies.values():
                if cookie.key == "serviceToken":
                    token = cookie.value
            status = r.status
        if not token:
            _LOGGER.warning(
                "xiaoai_listener login sid=%s no serviceToken "
                "status=%s cookie_keys=%s", sid, status, cookie_keys)
            if _retry and self.pass_token:
                # Stale passToken can pass serviceLogin yet fail at STS;
                # drop it and redo full password auth once.
                self.pass_token = None
                return await self.login(sid, _retry=False)
            raise XiaoaiAuthError(f"no serviceToken sid={sid}")
        self._sid_tokens[sid] = (resp.get("ssecurity"), token)
        if sid == "micoapi":
            self.service_token = token
        _LOGGER.debug("xiaoai login ok sid=%s userId=%s", sid, self.user_id)
        return self._sid_tokens[sid]

    async def _identity_request(self, method, url, **kwargs):
        cookies = {"identity_session": self._identity_session,
                   **self._account_cookies}
        async with self.session.request(
            method, url, cookies=cookies,
            headers={"User-Agent": self.ua}, **kwargs,
        ) as resp:
            raw = await resp.read()
            resp_cookies = {c.key: c.value for c in resp.cookies.values()}
        text = raw.decode(errors="ignore")
        if text.startswith("&&&START&&&"):
            text = text[11:]
        try:
            data = json.loads(text)
        except ValueError:
            data = {}
        return data, resp_cookies

    async def send_verify_ticket(self, url):
        """Start identity verification; sends SMS/email code. Returns channel."""
        parsed = parse.urlsplit(url)
        # Browser flow first opens authStart, then identity/list with the
        # same sid/context query.
        await self._identity_request_no_session(url)
        query = parse.parse_qsl(parsed.query)
        if not any(k == "supportedMask" for k, _ in query):
            query.append(("supportedMask", "0"))
        list_url = parse.urlunsplit(parsed._replace(
            path="/identity/list", query=parse.urlencode(query)))
        data, cookies = await self._identity_request_no_session(list_url)
        self._identity_session = cookies.get("identity_session")
        if not self._identity_session:
            raise XiaoaiAuthError("identity session missing")
        flag = data.get("flag")
        options = [o for o in (data.get("options") or [flag])
                   if isinstance(o, int) and o in (4, 8)]
        if not options:
            raise XiaoaiAuthError("no supported verify method")
        self._identity_flag = flag if flag in options else options[0]
        channel = "Phone" if self._identity_flag == 4 else "Email"
        probe, _ = await self._identity_request(
            "GET", "https://account.xiaomi.com/identity/auth/"
            f"verify{channel}",
            params={"_flag": self._identity_flag, "_json": "true"})
        if probe.get("code") != 0:
            raise XiaoaiAuthError("verify channel unavailable")
        data, _ = await self._identity_request(
            "POST", "https://account.xiaomi.com/identity/auth/"
            f"send{channel}Ticket",
            params={"_dc": int(time.time() * 1000)},
            data={"retry": 0, "_json": "true", "icode": ""})
        if data.get("code") == 87001:
            raise XiaoaiAuthError("need_captcha")
        if data.get("code") != 0:
            raise XiaoaiAuthError(
                f"send ticket failed code={data.get('code')} "
                f"desc={data.get('desc') or data.get('description')}")
        return channel

    async def _identity_request_no_session(self, url):
        self._identity_session = ""
        return await self._identity_request("GET", url)

    async def verify_ticket(self, ticket, sid):
        """Submit the code, then finish login for sid and store token."""
        channel = "Phone" if self._identity_flag == 4 else "Email"
        data, _ = await self._identity_request(
            "POST", "https://account.xiaomi.com/identity/auth/"
            f"verify{channel}",
            params={"_dc": int(time.time() * 1000)},
            data={"_flag": self._identity_flag, "ticket": ticket,
                  "trust": "false", "_json": "true"})
        if data.get("code") != 0:
            raise XiaoaiAuthError(
                f"verify rejected code={data.get('code')}")
        if location := data.get("location"):
            async with self.session.get(
                    location, headers={"User-Agent": self.ua}) as r:
                await r.read()
                for hist in r.history:
                    for cookie in hist.cookies.values():
                        if cookie.key == "serviceToken":
                            self._sid_tokens[sid] = (None, cookie.value)
                for cookie in r.cookies.values():
                    if cookie.key == "serviceToken":
                        self._sid_tokens[sid] = (None, cookie.value)
                    self._account_cookies[cookie.key] = cookie.value
        # Identity now trusted: redo login to capture ssecurity+token.
        return await self.login(sid)

    def export_state(self):
        return {
            "user_id": self.user_id,
            "cuser_id": self.cuser_id,
            "pass_token": self.pass_token,
            "sid_tokens": {k: list(v) for k, v in self._sid_tokens.items()},
            "account_cookies": self._account_cookies,
        }

    def import_state(self, state):
        if not state:
            return
        self.user_id = state.get("user_id") or self.user_id
        self.cuser_id = state.get("cuser_id") or self.cuser_id
        self.pass_token = state.get("pass_token") or self.pass_token
        for sid, pair in (state.get("sid_tokens") or {}).items():
            if pair and len(pair) == 2:
                self._sid_tokens[sid] = tuple(pair)
        if "micoapi" in self._sid_tokens:
            self.service_token = self._sid_tokens["micoapi"][1]
        self._account_cookies = state.get("account_cookies") or {}

    def _cookies(self, device_id=None):
        cookies = {
            "deviceId": device_id or self.device_id,
            "serviceToken": self.service_token or "",
            "yetAnotherServiceToken": self.service_token or "",
            "userId": str(self.user_id or ""),
            "locale": "zh_CN",
            "timezone": "GMT+08:00",
            "channel": "MI_APP_STORE",
        }
        if self.cuser_id:
            cookies["cUserId"] = str(self.cuser_id)
        return cookies

    async def _device_list_master(self, master):
        uri = (f"/admin/v2/device_list?master={master}"
               f"&requestId=app_ios_{_random(30)}")
        async with self.session.get(
            "https://api2.mina.mi.com" + uri,
            cookies=self._cookies(), headers={"User-Agent": self.ua},
        ) as resp:
            result = await resp.json(content_type=None)
        _LOGGER.debug("device_list master=%s code=%s count=%s", master,
                      (result or {}).get("code"),
                      len((result or {}).get("data") or []))
        return result

    async def device_list(self):
        if not self.service_token:
            await self.login()
        devices = {}
        for master in (0, 1):
            result = await self._device_list_master(master)
            if not result or result.get("code") != 0:
                await self.login()
                result = await self._device_list_master(master)
            for device in (result or {}).get("data") or []:
                devices[device.get("deviceID")] = device
        for panel in await self.discover_panels(
                getattr(self, "manual_panel_uuids", ())):
            devices[panel["deviceID"]] = panel
        _LOGGER.warning("xiaoai_listener discovered %s device(s): %s",
                        len(devices), [
                            (d.get("name"), d.get("hardware"))
                            for d in devices.values()])
        return list(devices.values())

    async def miot_device_list(self):
        """All Mi Home devices via xiaomiio cloud (signed request)."""
        if "xiaomiio" not in self._sid_tokens:
            await self.login("xiaomiio")
        ssecurity, token = self._sid_tokens["xiaomiio"]
        uri = "/home/device_list"
        data = json.dumps({"getVirtualModel": True, "getHuamiDevices": 1,
                           "get_split_device": False,
                           "support_smart_home": True})
        nonce = base64.b64encode(
            os.urandom(8) + int(time.time() / 60).to_bytes(4, "big")
        ).decode()
        snonce = base64.b64encode(_hashlib.sha256(
            base64.b64decode(ssecurity) + base64.b64decode(nonce)
        ).digest()).decode()
        msg = "&".join([uri, snonce, nonce, "data=" + data])
        sign = base64.b64encode(hmac.new(
            base64.b64decode(snonce), msg.encode(),
            _hashlib.sha256).digest()).decode()
        async with self.session.post(
            "https://api.io.mi.com/app" + uri,
            data={"_nonce": nonce, "data": data, "signature": sign},
            cookies={"userId": str(self.user_id or ""),
                     "serviceToken": token,
                     "PassportDeviceId": self.device_id},
            headers={"User-Agent": self.ua,
                     "x-xiaomi-protocal-flag-cli": "PROTOCAL-HTTP2"},
        ) as resp:
            result = await resp.json(content_type=None)
        return ((result or {}).get("result") or {}).get("list") or []

    async def smart_panel_info(self, device_id):
        async with self.session.get(
            "https://api2.mina.mi.com/admin/smart_panel/device_info"
            f"?deviceId={device_id}&requestId=app_ios_{_random(30)}",
            cookies=self._cookies(), headers={"User-Agent": self.ua},
        ) as resp:
            result = await resp.json(content_type=None)
        return result or {}

    async def discover_panels(self, manual_uuids=()):
        """Every known route to panel MiNA UUIDs, all logged.

        1) Mi Home cloud voice devices -> smart_panel/device_info by did
        2) manually supplied UUIDs -> device_info
        Returns list of panel device dicts ready for conversation polling.
        """
        panels = {}
        summary = []
        try:
            miot = await self.miot_device_list()
        except Exception as err:  # noqa: BLE001
            summary.append(f"miot_error={err}")
            miot = []
        voice = [d for d in miot if any(
            k in (d.get("model") or "")
            for k in ("controller", "tv", "wifispeaker"))]
        for d in voice:
            did = str(d.get("did"))
            try:
                result = await self.smart_panel_info(did)
            except Exception as err:  # noqa: BLE001
                summary.append(f"{d.get('name')}/{did}:error={err}")
                continue
            data = result.get("data")
            summary.append(
                f"{d.get('name')}/{d.get('model')}:"
                f"code={result.get('code')},"
                f"uuid={'yes' if isinstance(data, dict) and data.get('deviceID') else 'no'}")
            if isinstance(data, dict) and data.get("deviceID"):
                data.setdefault("name", d.get("name"))
                panels[data["deviceID"]] = data
        for entry in manual_uuids:
            name, _, uuid = entry.partition("=")
            if not uuid:
                uuid, name = name, ""
            uuid = uuid.strip()
            if not uuid or uuid in panels:
                continue
            try:
                result = await self.smart_panel_info(uuid)
            except Exception as err:  # noqa: BLE001
                summary.append(f"manual/{uuid}:error={err}")
                continue
            data = result.get("data")
            summary.append(
                f"manual {name or uuid[:8]}:code={result.get('code')},"
                f"hardware={data.get('hardware') if isinstance(data, dict) else '?'}")
            if isinstance(data, dict) and data.get("deviceID"):
                if name.strip():
                    data["name"] = name.strip()
                panels[data["deviceID"]] = data
        # Verify conversation access for every panel found.
        for panel in panels.values():
            try:
                code, records = await self._conversation_records(
                    panel.get("hardware") or "", panel.get("deviceID"),
                    extra_cookies={
                        "did": str(panel.get("miotDID") or ""),
                        "hardware": panel.get("hardware") or ""})
                summary.append(
                    f"conv {panel.get('name')}/{panel.get('hardware')}:"
                    f"code={code},records={len(records)}")
            except Exception as err:  # noqa: BLE001
                summary.append(f"conv {panel.get('name')}:error={err}")
        _LOGGER.warning("xiaoai_listener panel discovery | %s",
                        " | ".join(summary))
        return list(panels.values())

    async def _conversation_records(self, hardware, device_id,
                                    extra_cookies=None):
        url = CONVERSATION_API.format(
            hardware=hardware, timestamp=int(time.time() * 1000))
        async with self.session.get(
            url, cookies={**self._cookies(device_id),
                          **(extra_cookies or {})},
            headers={"User-Agent": self.ua},
        ) as resp:
            result = await resp.json(content_type=None)
        data = (result or {}).get("data")
        records = []
        if data:
            try:
                records = json.loads(data).get("records") or []
            except (ValueError, AttributeError):
                records = []
        return (result or {}).get("code"), records

    async def conversation_records(self, device):
        code, records = await self._conversation_records(
            device.get("hardware") or "", device.get("deviceID"),
            extra_cookies={
                "did": str(device.get("miotDID") or ""),
                "hardware": device.get("hardware") or "",
            })
        if code not in (0, None):
            raise XiaoaiAuthError(f"conversation code={code}")
        return records
