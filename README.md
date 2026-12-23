# 羽墨季 · 实时语音助手

> **免按钮、本地推理的中文实时语音对话应用。** 打开网页即自动开麦，说完即识别、即回答、即发声——不用点录音键，语音也不上传第三方。

![羽墨季](background.png)

名字叫「羽墨季」，但它不是陪伴式女友口吻，而是一个**客观、直接、有独立判断的语音助手**：先给结论和关键事实，涉及实时信息先联网核实，查不到就直说，不编造、不迎合、不写诗。

| 环节 | 方案 | 运行位置 |
|---|---|---|
| 端点检测 / 抗噪 | Silero VAD v5 ONNX + 前端 RMS/FFT 门控 | 本地 CPU |
| 语音识别 | SenseVoice-small（sherpa-onnx int8）／faster-whisper-small 兜底 | 本地 CPU |
| 语言模型 | Qwen3.5-4B-Q4_K_M（llama.cpp OpenAI 兼容接口） | 本地 GPU |
| 语音合成 | Edge 晓晓原声 `zh-CN-XiaoxiaoNeural` | 微软云（唯一联网环节） |
| 联网检索 | Bing 搜索页 / wttr.in 天气 / open.er-api 汇率 | 公网，免 API Key |

除 TTS 外全部在本机完成。语音链路纯 CPU，4B 模型在 GTX 960M 上走 GPU，16GB 内存无压力。

---

## 目录

- [核心特性](#核心特性)
- [一键启动](#一键启动)
- [链路架构](#链路架构)
- [端口说明](#端口说明)
- [项目结构](#项目结构)
- [配置说明](#配置说明)
- [排障与已知约定](#排障与已知约定)
- [仓库信息](#仓库信息)

---

## 核心特性

**免按钮即时语音**
- 页面打开即请求麦克风权限并自动开麦，无需任何触发按钮。
- 前端做 16kHz / 16bit PCM 采集，base64 编码后经 WebSocket 发送。
- 静音 550ms 自动收句；30 秒安全超时防止一直录。
- 说话期间可随时打断 AI 播报（barge-in），截停语音并清空预卷缓冲。

**抗风噪 / 震动 / 漏麦**
- 采集链路 85Hz 硬件高通，直接削掉风声、桌面震动、空调的隆隆声。
- 开麦前 1.5 秒校准底噪，实际门限 = `max(0.018, 底噪 × 3.0)`：安静房间灵敏，嘈杂环境自动抬高。
- FFT 低频占比超过 75% 判为干扰，不计入说话。
- AI 播完后 1.5 秒冷却期，等扬声器余音散掉再恢复收音，防止自我对话循环。
- 服务端 Silero VAD v5 再兜一层，纯静音直接丢弃。
- STT 之后还有双层口播过滤（36 条强词 + 短文本广告密度 + 短语重复 ≥3 次），挡视频/直播漏麦的「点赞订阅打赏」。

**客观事实型回答**
- 常驻事实性硬约束：先给结论和关键事实，一两句到三句，不超过 80 字，全部简体中文。
- 天气、汇率、新闻、价格等实时问题先经 `websearch.py` 检索，结果进系统提示；查不到就返回 `_NO_WEB_RESULT`，要求模型直说不确定，禁止编造数字。
- 对仗诗句守卫与出口清洗，避免拽文和 Markdown 污染语音播报。
- 对话历史按连接维护 8 轮滚动窗口，仅存进程内存、不落盘。

**音色锁定**
- 语音固定为 Edge `zh-CN-XiaoxiaoNeural` 默认参数，与项目内参考音频 `AI女友.wav` 同源（ECAPA 说话人相似度 0.963）。
- 提供温柔 / 羞涩 / 活泼 / 沉静四档，只微调语速（rate），pitch 恒为 `0Hz` 以保持音色不变。
- 3 路并行竞速 + 5.5 秒超时，全失败则只回文字不出声，不切到其它音色。

---

## 一键启动

### 方式一：双击桌面快捷方式「羽墨季语音」

桌面快捷方式由 `make_shortcut.py` 生成（COM 原生创建，Icon 用 `羽墨季星球.ico`，窗口最小化不弹脸）。双击后自动开浏览器到 `http://127.0.0.1:8780/Live-vocies.html`，开麦即用。

### 方式二：双击项目内 `启动羽墨季.bat`

它按顺序做三件事：

1. 检查本地模型服务（`127.0.0.2:8000/health`）与联网网关（`127.0.0.1:8000/__ws/health`），任一不通就调用 `E:\本地引擎\launcher.py --ensure` 自动拉起；
2. 检查 8780 是否已监听，未监听则后台启动 `launcher.py`（控制台最小化，**不要关它，关掉即停服**）；
3. 轮询 `http://127.0.0.1:8780/api/health` 最多 45 秒，通过即打开页面。已在运行则直接开页面，不重复启动。

> ⚠️ `启动羽墨季.bat` 必须是 **GBK 编码 + CRLF 换行**，否则 cmd 会把中文行截断成乱码命令。`make_shortcut.py` 里的 `fix_bat()` 会自动修正。

### 方式三：命令行手动启动

```bat
cd /d "E:\Woekbuddy mulu\模型\vocies-live"
C:\Users\Dell\.workbuddy\binaries\python\envs\vocies-live\Scripts\python.exe -u launcher.py
```

`launcher.py` 先跑 `healthcheck.run_healthcheck()`（校验参考音频可解码 + 8780 端口状态），再 `asyncio.run(pipeline.serve())`。

### 运行依赖

| 依赖 | 位置 / 说明 |
|---|---|
| Python 环境 | 托管 venv `C:/Users/Dell/.workbuddy/binaries/python/envs/vocies-live`，依赖已装齐；`requirements.txt` 列了 pip 包，可用于重建 |
| 本地引擎 | `E:\本地引擎`（llama.cpp `llama-server.exe` + 网关），提供 `8000` 端口上的模型与联网能力 |
| 大模型 | `E:\model\qwen3-5-4B-Q4_K_M.gguf`（约 2.71 GB） |
| SenseVoice 模型 | `E:\model\sense-voice-zh-en-ja-ko-yue`（`model.int8.onnx` + `tokens.txt`，纯 ASCII 路径） |
| VAD 模型 | `models/vad/silero_vad_v5.onnx`（项目内，约 2.2 MB） |
| Whisper 兜底 | `models/faster-whisper-small`（项目内，约 461 MB，仅 SenseVoice 异常时启用） |
| 浏览器 | Edge / Chrome，需允许麦克风权限；本地打开 `http://127.0.0.1` 属安全上下文，无需 HTTPS |

> 换机器部署时，需要改的是 `config.json` 里的 `llm.base_url`、`llm.model`、`stt.sensevoice_dir`，以及 `启动羽墨季.bat` 里的 `PY` 与 `cd /d` 路径。

---

## 链路架构

一次说话的完整流转（**HTTP 页面/API 与 WebSocket 共用 8780 单端口**）：

```
 ┌──────────────────────────────────────────────────────────────┐
 │  浏览器  Live-vocies.html                                     │
 │  开麦即采 16k/16bit PCM · 85Hz 高通 · 底噪校准 · FFT 抗干扰    │
 │  静音 550ms 收句 · barge-in 可打断 · base64 经 WS 上行        │
 └───────────────────────────┬──────────────────────────────────┘
                             │  ws://127.0.0.1:8780
                             ▼
 ┌──────────────────────────────────────────────────────────────┐
 │  pipeline.py  ·  websockets.serve(process_request=...)       │
 │                                                              │
 │  ① VAD     Silero VAD v5 ONNX（CPU）                          │
 │            thresh 0.6 / min_speech 512ms / min_silence 128ms  │
 │            纯静音 fail-closed，直接丢弃                        │
 │                          │                                   │
 │  ② STT     SenseVoice-small int8 ONNX（CPU，约 0.2~0.3s）     │
 │            sherpa-onnx · 4 线程 · lang zh · ITN               │
 │            异常自动回退 faster-whisper-small（约 2.6~3.2s）    │
 │            _is_valid_utterance 口播过滤 + 短语重复兜底         │
 │                          │                                   │
 │  ③ 检索    websearch.py（按问题触发）                          │
 │            cn.bing.com / wttr.in / open.er-api.com            │
 │            实时信息先查再答；查不到返回 _NO_WEB_RESULT          │
 │            knowledge.py：n-gram 词频检索（山海经语料）         │
 │                          │                                   │
 │  ④ LLM     Qwen3.5-4B-Q4_K_M via llama.cpp                   │
 │            http://127.0.0.2:8000/v1 · temp 0.5 · max 80 tok  │
 │            8 轮滚动记忆 · _build_messages 常驻硬约束           │
 │            _looks_poetic / _sanitize_reply 出口清洗            │
 │                          │                                   │
 │  ⑤ TTS     edge-tts  zh-CN-XiaoxiaoNeural                     │
 │            3 路并行竞速 · 5.5s 超时 · 失败只回文字             │
 └───────────────────────────┬──────────────────────────────────┘
                             │  reply 文本 + mp3（文字等音频合成完才发）
                             ▼
 ┌──────────────────────────────────────────────────────────────┐
 │  浏览器播放音频 · 显示文字 · 1.5s 冷却后回到聆听态             │
 └──────────────────────────────────────────────────────────────┘
```

**为什么这么设计：**

- **文字刻意等 TTS 合成完才下发**，消除「文字先出 1~3 秒、声音后到」的时间线错位。
- **WebSocket 帧上限放宽到 8MB**：免按钮模式下说 30 秒，16k/16bit PCM 经 base64 约 1.28MB，会触发默认 1MB 上限的 `1009` 断线；8MB 约合 180 秒语音。
- **预启动三项预热**：服务起来后后台并行预热 STT 模型、缓存系统提示词（LLM），避免用户第一句话卡住。仅当 TTS 引擎为 `local-kokoro` 时才预热本地音色（当前配置不走这条）。
- **HTTP 与 WS 同端口**：`websockets.serve(..., process_request=config_server.http_process_request)` 在同一端口分流，不用再开第二个端口。

---

## 端口说明

| 端口 | 监听地址 | 服务 | 说明 |
|---|---|---|---|
| **8780** | `127.0.0.1`（默认） | 羽墨季语音服务 | HTTP 静态页 + `/api/*` + WebSocket **共用** |
| **8000** | `127.0.0.1` | 本地引擎联网网关 | `/__ws/health` 为健康检查端点 |
| **8000** | `127.0.0.2` | llama-server | OpenAI 兼容接口 `/v1`，模型 `qwen3-5-4B-Q4_K_M.gguf` |

> 网关与 llama-server 同为 8000，靠不同回环地址区分；语音服务通过 `127.0.0.2:8000/v1` 直连模型，不经联网网关。

**8780 上的 HTTP 接口：**

| 路径 | 方法 | 返回 |
|---|---|---|
| `/`、`/index.html`、`/Live-vocies.html` | GET | 语音对话页面（根路径直接返回） |
| `/api/health` | GET | 参考音频可解码状态、采样率/时长、8780 端口状态 |
| `/api/public-config` | GET | 前端公开配置：模型名、LLM 地址、`ws_url`、角色名、TTS 音色与风格列表 |
| `ws://<host>:8780` | WS | 语音对话通道（接收 base64 PCM / `text` / `config` / `reset`） |

**WebSocket 消息类型：**

| 客户端发送 | 说明 |
|---|---|
| base64 PCM 字符串 | 16kHz 16bit 单声道语音帧 |
| `{"type": "text", "text": "..."}` | 纯文字对话（同样走 TTS 播报） |
| `{"type": "config", ...}` | 覆盖当前连接的配置，不写回磁盘 |
| `{"type": "reset"}` | 清空本连接对话记忆，返回 `reset_ack` |

**静态资源安全白名单：** 只放行 `.html/.css/.js/.json/.png/.jpg/.wav/.mp3/.ico`，且显式拒绝 `config.json` 与两个日志文件。`config.json`、源码、日志不会被 HTTP 下载。

**局域网 / 手机访问：** 把 `config.json` 中 `server.host` 改为 `"0.0.0.0"`，重启服务后用 `http://<电脑局域网IP>:8780` 打开。前端 WebSocket 地址由 `/api/public-config` 按请求 Host 头动态生成，无需手改；注意此时同网段设备都能访问，别在不可信网络开放。

---

## 项目结构

| 文件 | 职责 |
|---|---|
| `Live-vocies.html` | 前端单页：免按钮录音、抗干扰门控、波形/粒子效果、播放与打断 |
| `particle-orb.js` / `particle-orb.css` | 粒子球视觉与页面样式 |
| `pipeline.py` | 核心管道：VAD→STT→检索→LLM→TTS 编排、会话记忆、WS 与音频处理 |
| `launcher.py` | 启动器：健康检查 + 启动管道 |
| `config_server.py` | 同端口 HTTP 静态服务与 `/api/*` 接口、资源白名单 |
| `config.py` / `config.json` | 集中读取配置，权威默认值 |
| `healthcheck.py` | 启动时校验 `AI女友.wav` 可解码与端口状态 |
| `stt.py` | 双引擎 STT：SenseVoice 默认、faster-whisper 异常回退 |
| `vad_utils.py` | Silero VAD v5 ONNX 推理封装 |
| `llm_client.py` | 本地 llama.cpp OpenAI 兼容客户端 |
| `tts_edge.py` | Edge 晓晓音色合成，3 路竞速 |
| `tts_kokoro.py` | 本地 Kokoro 备用引擎（当前未启用，保留代码） |
| `websearch.py` | 联网检索：Bing / 天气 / 汇率 |
| `knowledge.py` / `inject_knowledge.py` | n-gram 知识库检索与语料注入 |
| `启动羽墨季.bat` | Windows 一键启动脚本 |
| `make_shortcut.py` | 生成/刷新桌面快捷方式，并修正 bat 编码 |
| `requirements.txt` | pip 依赖清单 |
| `AI女友.wav` | 音色基准素材（仅作存在性/可解码校验，不参与合成） |
| `background.png` / `羽墨季星球.ico` | 页面背景与桌面图标 |
| `knowledge/shanhaijing.txt` | 山海经知识语料 |
| `models/vad/silero_vad_v5.onnx` | VAD 模型 |
| `models/faster-whisper-small/` | Whisper 兜底模型 |

---

## 配置说明

`config.json` 是权威默认配置，主要段落：

| 段 | 关键项 | 当前值 |
|---|---|---|
| `llm` | `base_url` / `model` / `temperature` / `max_tokens` | `http://127.0.0.2:8000/v1` / `E:\model\qwen3-5-4B-Q4_K_M.gguf` / `0.5` / `80` |
| `stt` | `engine` / `sensevoice_dir` / `sensevoice_threads` | `sensevoice` / `E:\model\sense-voice-zh-en-ja-ko-yue` / `4` |
| `vad` | `thresh` / `min_speech_ms` / `min_silence_ms` | `0.6` / `512` / `128` |
| `tts` | `engine` / `voice` / `style` | `edge-tts` / `zh-CN-XiaoxiaoNeural` / `温柔` |
| `server` | `host` / `http_port` | `127.0.0.1` / `8780` |
| `websearch` | `enabled` / `max_results` / `timeout` | `true` / `5` / `8` |
| `role` | `name` / `age` / `occupation` / `style` / `rules` | `羽墨季` / `28` / `杭州水彩画师` / 客观直接语音助手 |

**几条踩过坑才定下的约定，改之前先想清楚：**

1. **音色只准以 ECAPA 说话人相似度优化，不准用 F0 中位数拟合 pitch。** F0 会被问句语调污染，曾据此误算 `pitch=-11Hz`，导致相似度从 0.963 掉到 0.712；pitch 相似度是 0Hz 单峰，一偏就变形。rate 基本不改音色，只改时长。
2. **不混用 Kokoro / Piper。** Kokoro `zf_xiaoxiao` 相似度仅 0.696，与基准不同人；`tts_kokoro.py` 留作备用代码，不要启用。
3. **绝不可把违禁句式当反例写进 `role.rules`。** 会造成负向锚定，模型反而照着写。
4. **职业默认不注入 system prompt。** `_occupation_hint` 仅当用户句或近 4 条历史命中相关关键词时才注入；把「杭州/水彩/画画」写进常驻规则或负向清单会触发负向锚定，模型反而主动提。
5. **前端下发的 `{type: config}` 只覆盖当前连接**，不写盘；要永久改配置请编辑 `config.json`。
6. `config_version` 用于前端判断配置是否更新；改动 `config.json` 后建议递增。

---

## 排障与已知约定

| 症状 | 排查方向 |
|---|---|
| 页面打不开 | 看 `启动羽墨季.bat` 是否弹「启动超时」→ 查 `launcher.stderr.log`；确认 8780 未被占用 |
| 首句很慢 | 服务启动后 STT 与 LLM 在后台预热，等几秒；首次冷加载本地 4B 模型可能需数十秒 |
| 识别不出 / 老触发 | 调 `Live-vocies.html` 的 `VOL_THRESHOLD`（默认 0.018）与 `MAX_LOW_RATIO`（0.75）；离麦 30~60cm 说话 |
| 有声音但文字先出 | 正常不会；若出现说明改过 `_reply_and_speak` 的发送顺序 |
| 模型答非所问 / 编数字 | 确认 `websearch.enabled=true` 且 8000 网关可用；`_NO_WEB_RESULT` 时模型应直说查不到 |
| 想清空记忆 | 点前端的清空按钮（`{type: reset}`）或重启服务；历史不落盘 |
| 需要手机访问 | `server.host` 改 `0.0.0.0` 并放行防火墙 8780 |

> 注：`healthcheck.py` 顶部旧注释仍写着「TTS 主引擎为本地 Kokoro」，那是早期版本遗留，实际以 `config.json` 的 `edge-tts` 为准。

---

## 仓库信息

**GitHub About（一句话）：**

```text
免按钮的中文实时语音助手 · SenseVoice + Qwen3.5-4B + Edge 晓晓，本地推理
```

**建议 Topics：**

`speech-assistant` `realtime-voice` `voice-chat` `sensevoice` `silero-vad` `llama-cpp` `edge-tts` `chinese` `local-llm` `whisper`

**发布前提醒：** 本仓库不含模型权重（`models/faster-whisper-small/model.bin` 约 461MB，SenseVoice 与 4B GGUF 也在外部目录），克隆后需按「运行依赖」一节自行准备模型与本地引擎；`config.json` 与 `启动羽墨季.bat` 内含本机绝对路径，换机部署需按注释调整。如需公开分发，请自行添加 LICENSE 文件。
