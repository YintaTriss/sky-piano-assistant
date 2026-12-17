# Sky弹琴助手

> 把喜欢的歌变成光遇琴谱，再让电脑端《光·遇》自己弹出来。**扒谱 → 原谱试听 → 入库 → 自动弹琴**，一个 Windows 桌面软件一站式搞定。

[![License: MIT OR Apache-2.0](https://img.shields.io/badge/license-MIT%20OR%20Apache--2.0-blue.svg)](#-许可与致谢)
[![Platform](https://img.shields.io/badge/platform-Windows%2010%2F11%20x64-0078D4.svg)](#-下载与运行)
[![Python](https://img.shields.io/badge/Python-3.13-3776AB.svg)](https://www.python.org/)

> 本项目为个人自用、免费分享、非商业的开源工具；与 thatgamecompany / 网易 / FeverGames / Kyutai / Spotify / Meta 均无关联、未获其背书。

## ✨ 功能一览

### 扒谱转谱
- 输入：B 站等视频链接/整段分享文案、本地音视频、MIDI；拖拽文件也行。
- 输出：光遇 15 键 SkyStudio 曲谱（UTF-16LE + BOM 的 .txt），自动入库「我的曲谱」，可选简谱预览、键位/数字谱 PNG。
- 基础引擎：≤15 分钟默认云端 MuScriptor；超长自动回退本机 Basic Pitch ONNX；可强制「始终使用本地转谱」。结果统计与友好错误提示。
- **人声优先编曲（人声歌曲时推荐，整首本机处理）**：与「纯音乐优先编曲」互斥，开启一个另一个自动关闭；两个都关闭则走原始转谱。开启后可用「编曲 · 高音伴奏风格」选择：
  - **自动和弦高音（推荐）**：Demucs 分离人声/贝斯/伴奏 → 人声轨提取单旋律 + 贝斯低音 + 按低音根音生成的自动和弦高音；整体底色稳定、和声贴合；
  - **连续原声高音**：人声主旋律 + 低音 + 独立伴奏轨中的高置信度连续高音，更贴人声旋律；
- **纯音乐优先编曲（无人声器乐 / 钢琴 / 电音纯音乐）**：整首本机分轨后，以器乐伴奏轨提取主奏旋律（同样支持自动和弦 / 连续原声高音两种风格），再叠加贝斯低音与高音层；输出标题带 `（纯音乐·…版）` 后缀。
  - 输出自动加后缀 `（自动和弦版）` / `（连续原声高音版）` / `（纯音乐·自动和弦版）` / `（纯音乐·连续高音版）`；附分层统计与人声/主奏保留率。模型权重随完整版离线打包，不上传云端。
  - 说明：编曲算法为启发式（人声最高音线 + 低音/和弦规则），不等同于原曲完整编曲；基础转谱质量仍取决于音源，建议生成后先用「试听原谱」核对。

### 曲库 · 演奏
- 内置约 **1574 首可用** SkyStudio 曲谱（来自 SkyAutoMusic 社区曲库）+「我的曲谱」+ 收藏；搜索、筛选、**删除我的曲谱**（二次确认，内置只读，演奏中禁止删除）。
- **试听原谱**：纯本机 Web Audio 合成钢琴声，不向游戏发送任何按键、不受同键保护影响；支持**可拖动进度条**，停止后保留进度，下一次从该处继续；旁有很小的循环按钮，悬停提示“循环播放”，点亮后当前试听会一直循环到停止/切换；与游戏演奏互斥；旁有小号循环按钮（悬停提示“循环播放”），开启后试听会一直循环当前曲目，直到停止/切换。
- **自动弹琴**：F5/按钮开始，**F6 暂停/继续**，F7 停止。演奏页提供**演奏播放模式**：**播放完停止（默认）** / **顺序播放**（按当前曲库列表自动下一首，最后一首结束）/ **随机播放**（从当前列表随机下一首，尽量不立刻重复）/ **单曲循环**（自动从头重弹，直到停止或切换模式）；模式选择会保存在本机配置中。默认**后台演奏开启**（不抢前台、不置顶、不锁鼠标）；可切换前台模式。
- **弹奏进度可拖动**：播放/暂停/倒计时中拖动后立即跳转（暂停时保持暂停）；未开始时也可先选起点再开始。
- **同键快连保护（300ms）**：默认**关闭（原谱）**——好的原谱尽量原样弹。若游戏漏音严重可切「智能合并（漏音严重时推荐）」丢弃/合并 300ms 内重复同键，或「八度补节奏」用相邻八度替代。实测游戏对同一琴键约 300ms 内快速重触发有限制；此为可选听感适配，不修改曲谱文件。
- 后台按键采用 Win32 `PostMessage` + VK/硬件扫描码，仅 0.9s 以上长停顿才重新同步激活（避免快音被延迟 60ms）；前台采用带扫描码系统按键与焦点守护。

### 其他
- **悬浮控制条 Pro（高级演奏选项，默认关闭）**：Windows 原生无焦点置顶半透明渐变卡片；支持进度条拖动 seek、上一首/下一首、倍速循环、播放/继续/暂停/停止、拖动窗口与 × 隐藏；就绪时也显示。
- **实时调整**：演奏/暂停/倒计时中可即时改倍速并立即生效（歌曲位置连续）；同键快连保护在演奏中锁定，按 F6 暂停或停止后即可修改，暂停时修改会在恢复时按新策略重排剩余音符。
- 中文界面、关于/致谢/版本、单实例、自动 UAC 提权（模拟按键需要与游戏相同权限等级）。
- 窗口位置保护：忽略离屏/最小化哨兵坐标并居中，不再出现“打开了看不到界面”。

## 📥 下载与运行

1. 从 [Releases](../../releases) 下载 `Sky弹琴助手-v1.0.0-win-x64.zip`（约 340MB，解压后约 852MB，完整包含人声优先编曲运行时）。
2. 解压到任意目录，运行 `Sky弹琴助手.exe`（免安装；首次运行可能被 Defender/SmartScreen 扫描，请核对发布页 SHA-256）。
3. 需要 Windows 10/11 x64。自动弹琴请先用管理员权限启动（弹出 UAC 选「是」），并打开电脑端《光·遇》进入可弹琴状态。
4. 自动弹琴仅供学习与娱乐；请合理使用。

## 🧭 使用建议

- **转谱效果优先**：先选「人声优先编曲 → 自动和弦高音」，或者在选项里选「关闭」走原始转谱；完成后**先点「试听原谱」**拖动检查整首，再开始弹奏。转谱结果不理想时可在「我的曲谱」删除，不要拿坏谱直接开弹。
- 原曲较长（如单曲循环 30 分钟）时，人声分离按整段音频耗时；建议先剪成单曲版本，或只保留要扒的段落。实测：3 分钟歌曲 CPU 分离约 1 分钟。
- 自动弹琴有漏音时，先确认光遇在前台/权限一致；如原谱本身密集合成过多，可尝试「智能合并」；若是好谱，保持关闭即可。游戏对同键快速重触发的限制与谱面质量是两个独立问题。

## 🗂 数据与目录

| 内容 | 位置 |
|---|---|
| 配置 | `%APPDATA%\SkyHelper\config.json`（含后台演奏、同键快连保护、窗口位置） |
| 我的曲谱 | `%APPDATA%\SkyHelper\library\` |
| 默认输出 | `我的音乐\Sky弹琴助手\`（可在高级选项修改） |
| 日志 | `%APPDATA%\SkyHelper\logs\` |
| 内置曲库/模型 | 安装目录 `_internal\assets\`（Basic Pitch、Demucs htdemucs 权重） |

## 🛠 从源码运行 / 开发

要求 Windows x64、Python 3.13（建议独立虚拟环境；完整人声分离依赖 PyTorch CPU，首次安装体积较大）。

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -U pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt -r requirements-dev.txt
.\.venv\Scripts\python.exe run.py                 # 桌面窗口（开发模式）
.\.venv\Scripts\python.exe run.py --server-only --port 8765
.\.venv\Scripts\python.exe -m pytest -q          # 测试
node --check web/app.js                            # 前端语法检查（可选）
```

打包（PyInstaller onedir + zip，完整包含模型与运行时）：

```powershell
.\.venv\Scripts\python.exe scripts\build_release.py
```

> 发布包较大是正常的：PyTorch CPU + htdemucs 权重约增加 600MB 解压体积。构建脚本 preflight 会校验前端/曲库、校验打包资源并生成 zip。

### 目录结构

```text
src/sky_helper/      后端：controller/server/player/keys/library/jobs/worker/local_transcribe/arrangement…
web/                 原生 HTML/CSS/JS 前端（无构建步骤）
assets/models/       basic_pitch/nmp.onnx、demucs/htdemucs 权重（各自许可）
assets/library/      内置 SkyStudio 曲库（第三方社区内容，见 THIRD_PARTY_NOTICES）
tests/               pytest 单元/API/集成测试与 fixtures
scripts/             发布构建、图标、验证脚本
docs/                构建、验证、设计文档与截图
```

## 🔬 关键实现说明

- **人声优先编曲**：`src/sky_helper/arrangement.py`。Demucs `htdemucs` 通过 `Separator(model="htdemucs", repo=<bundled model dir>)` 完全离线加载；三轨写 16-bit 单声道 WAV 后交给 Basic Pitch ONNX；人声最高音线经 muscriptor2sky `max_poly=1` 映射并合并 350ms 内同键碎音；低音轨 MIDI 按 +11 半音转调后映射到 C4–A4 低音区；自动和弦层按贝斯根音 C–A 生成高音区和弦，每隔 ≥625ms 一拍；连续高音层取伴奏轨时长≥130ms、力度≥0.32 的高置信度事件映射至 F5–C6。最终以人声 > 高音/低音/和弦的优先级做 300ms 同键去重，输出 SkyStudio 文本。冻结版已在空 Torch 缓存、空用户目录条件下离线端到端验证通过。
- **游戏按键**：`keys.py`/`player.py`；`PostMessageKeyboard` 后台发送、`SystemKeyboard` 前台发送；`seek/startMs` 时间轴按绝对单调时钟重建；`/api/player/seek`。
- **试听**：前端 `scheduleAuditionPlayback` 以 Web Audio 振荡器叠加音色，`/api/preview` 只读返回未应用同键保护的原始音符。
- **本地 Basic Pitch**：`local_transcribe.py` 为 Spotify Basic Pitch 0.4.0 ONNX 推理与后处理的精简移植（Apache-2.0，许可见 `licenses/basic_pitch/`）。
- **转谱质量经验**：Basic Pitch 对干净单线/单轨表现良好；直接识别整首流行混音容易产生大量重复低音或噪声。人声优先编曲把“人声旋律、低音、高音层”分开处理，正是为了解决这个问题。

## ✅ 测试与验证

- `python -m pytest -q` 覆盖播放器 seek/guard、API、曲库删除、试听、编曲规则、转码/上传等；当前发布前相关套件 62 项通过（不同环境按实际为准）。
- 维护者本地的验证记录、内部研究稿与构建草稿不随开源仓库分发；可复现的构建入口是 `scripts/build_release.py`，测试入口是 `pytest`。
- 已知限制详见 [CHANGELOG.md](CHANGELOG.md)。

## 🤝 参与贡献

欢迎 Issue / PR！请先阅读 [CONTRIBUTING.md](CONTRIBUTING.md)、[CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md) 与 [SECURITY.md](SECURITY.md)。提交前确认不包含个人音频、路径、令牌或未经授权的第三方素材；AI 辅助代码请自行审查并补充验证。

## 📄 许可与致谢

### 许可

- **本项目原创代码与文档**：采用 **[MIT](LICENSE-MIT) OR [Apache-2.0](LICENSE-APACHE)** 双许可，可任选其一，详见 [NOTICE](NOTICE)。
- 第三方组件、模型、服务与社区曲库保留各自许可/声明，不因本项目而重新许可：完整清单见 **[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)**。
- 特别说明：内置曲库来自 SkyAutoMusic 社区，原仓库未附 LICENSE 且声明仅供学习交流、严禁商用；这些曲谱**不在本项目 MIT/Apache 双许可范围内**，版权归各原制谱者。若权利人要求移除，请提交 Issue。

### 致谢

感谢以下项目与作者（排名不分先后）：

- **[muscriptor2sky](https://github.com/eeesssr/muscriptor2sky) / [muscriptor2sky-skill](https://github.com/eeesssr/muscriptor2sky-skill)** — eeesssr（MIT）：MIDI→光遇 15 键琴谱转换、渲染与云端转谱链路。
- **[SkyAutoMusic](https://github.com/Tloml-Starry/SkyAutoMusic)** — 傅卿何 / Tloml-Starry：灵感来源与社区曲库；原作者声明免费、仅供学习交流、严禁商用，本项目保留署名、来源与免责声明并仅作非商业整合。
- **[Basic Pitch](https://github.com/spotify/basic-pitch)** — Spotify AB（Apache-2.0）：本地音频转 MIDI 模型与推理后处理。
- **[Demucs](https://github.com/adefossez/demucs)** — Meta Platforms, Inc. and affiliates（MIT）：htdemucs 音源分离模型与实现。
- **[MuScriptor](https://muscriptor.kyutai.org/)** — Kyutai / Mirelo：公共音乐转 MIDI 服务；本项目仅为调用方，与官方无关联、未获背书。
- **PyTorch、ONNX Runtime、NumPy、SciPy、pretty_midi、mido、yt-dlp、imageio-ffmpeg、Pillow、pywebview、keyboard、pyautogui、psutil、pywin32、PyInstaller** 等所有开源依赖的维护者与贡献者。
- **[SkyMusicPlay-for-Windows](https://github.com/windhide/SkyMusicPlay-for-Windows)**（windhide）与 **[SkyMusicPlay Lite](https://github.com/Whitewind0987/sky-music-play-lite)**（Whitewind0987）：在按键消息兼容性、后台演奏与同键重触发问题上提供了宝贵的公开设计参考。
- **[Sky Auto Player](https://github.com/pumni/Sky-Auto-Player)** — pumni（GPL-3.0）：公开的演奏引擎设计（高精度计时、和弦批量输入、按住时长、试播/诊断与失焦保护等）给我们提供了研究与借鉴思路。
- **[LightMeetsPiano](https://github.com/StillMisty/LightMeetsPiano)** — StillMisty（Apache-2.0）：失焦自动暂停/松键的焦点保护、透明悬浮窗、倍速与全局热键设计给我们提供了思路参考。
- **[SkyAutoPianoCpp](https://github.com/NullVoid780/SkyAutoPianoCpp)** — HerokeyVN、NullVoid780（MIT）：长按模式、Lite/Strict 两档计时、多格式琴谱与歌单/速度控制给了我们功能规划上的启发。
- **[SMAP](https://github.com/LangHingA/Sky-MusaAutoPlay-SMAP-)** — LangHingA（GPL-3.0）、**[Youcomposer/SkyAutoMusic](https://github.com/Youcomposer/SkyAutoMusic)**（MPL-2.0）、**[Sky Music Nightly](https://github.com/Specy/genshin-music)**（AGPL-3.0）、**[skystudio-decrypt](https://github.com/bilibiliales/skystudio-decrypt)**（MIT）、**[Sky1984 Sheets Collection](https://github.com/Ai-Vonie/Sky1984-Sheets-Collection)** 与 **[vv314/sky-piano](https://github.com/vv314/sky-piano)**：作为开源光遇制谱/播放/曲库生态的公开研究参考与致谢，未复制其代码或素材。
- 说明：以上外部项目仅作公开资料、架构与产品思路研究；GPL/AGPL/MPL/无许可/自定义许可项目均未被复制代码、未引入为依赖，也不改变其各自许可。
- 感谢在真实《光·遇》环境中反复试听、测试并反馈问题的朋友们，尤其是帮助定位**转谱质量**与**游戏同键约 300ms 冷却**问题的用户——你们的耳朵比指标更可靠。

### 免责声明

- 本软件只做格式转换、本机合成试听与按键模拟，不附带任何商业录音；转谱他人作品请自行确认授权。
- 自动弹琴仅供个人学习与娱乐，请勿用于商业用途、破坏游戏公平性或违反游戏用户协议；账号或其他风险由使用者自行承担。
- 云端转谱会将音频发送给第三方公共 MuScriptor 服务；敏感音频请选择本机处理。云端服务可用性、限流与隐私政策由该第三方负责。
- 与 thatgamecompany、网易、FeverGames、Kyutai、Mirelo、Spotify、Meta 均无关联、未获其背书。
