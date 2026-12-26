# 小爱语音监听 XiaoAI Voice Listener for Home Assistant

知道**哪台小爱被唤醒、说了什么**，用于 HA 自动化。支持小爱音箱、智能屏，以及小米智能中控屏 / 智能家庭面板等带小爱的面板设备。

米家极客版不暴露「哪台被唤醒」，官方 Xiaomi Home 集成也没有面板的对话记录。本集成通过小米云对话记录接口轮询实现，延迟为轮询间隔（默认 3 秒，可调 1–60 秒）。

## 功能

- 小米账号登录（含短信/邮箱安全验证弹窗），token 持久化，重启不重登
- 音箱/智能屏自动发现；面板手动填 UUID（见下）
- 每台设备两个实体：
  - `sensor.<设备名>_对话`：状态 = 你最后一次说的话，属性含小爱回复、历史、时间
  - `binary_sensor.<设备名>_唤醒`：被唤醒说话后 `on` 保持 10 秒，方便状态触发
- 新对话触发事件 `xiaoai_listener_conversation`，含 `device_name` / `query` / `answer` / `hardware`

## 安装

HACS 自定义存储库添加本仓库（类别：集成），或把 `custom_components/xiaoai_listener` 复制到 HA 配置目录。重启后添加集成，输入小米账号密码。

## 面板 UUID

面板不在自动发现列表里，需要在集成选项「面板 MiNA UUID」里手动填，格式 `名字=UUID`，逗号分隔，例如：

```text
主卧面板=xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx,书房面板=yyyyyyyy-yyyy-yyyy-yyyy-yyyyyyyyyyyy
```

名字自己起，传感器和事件里的 `device_name` 就用这个名字。UUID 获取方式不在此公开说明，可在 Issues 里交流。

## 自动化示例

状态触发（哪台唤醒开哪台灯）：

```yaml
triggers:
  - trigger: state
    entity_id: binary_sensor.zhu_wo_mian_ban_huan_xing
    to: "on"
actions:
  - action: light.turn_on
    target:
      area_id: bedroom
```

事件触发（按内容和设备区分）：

```yaml
triggers:
  - trigger: event
    event_type: xiaoai_listener_conversation
conditions:
  - "{{ trigger.event.data.device_name == '主卧面板' and '晚安' in trigger.event.data.query }}"
actions:
  - action: light.turn_off
    target:
      area_id: bedroom
```

## 说明

- 只能检测到「说完一句话并生成对话记录」，唤醒未说话不触发；云端无实时唤醒状态接口
- 登录可能触发小米安全验证，集成内有验证弹窗；频繁重登会触发风控
- 非官方实现，小米接口变更可能导致失效
- 账号密码仅存于 HA 配置条目，token 持久化复用

## License

MIT
