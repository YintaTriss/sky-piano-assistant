# 第三方组件与许可说明 / Third-Party Notices

Sky弹琴助手 **原创代码与文档** 采用 **MIT OR Apache-2.0** 双许可（可任选其一）。下列第三方组件、模型、服务与内容不因本项目而被重新许可，各自遵循原许可证或原声明；分发或再发布时请保留本文件与对应许可文本。

## 直接整合或打包的组件

| 组件 | 作者 / 来源 | 许可 / 说明 |
|---|---|---|
| **muscriptor2sky** 1.6.1、**muscriptor2sky-skill** 1.1.1 | eeesssr · https://github.com/eeesssr/muscriptor2sky · https://github.com/eeesssr/muscriptor2sky-skill | MIT License。MIDI → 光遇 15 键 SkyStudio 琴谱；本项目复用其转换与渲染能力并调用其转谱流水线 |
| **SkyAutoMusic** | 傅卿何 / Tloml-Starry · https://github.com/Tloml-Starry/SkyAutoMusic | 仓库未附 LICENSE；原作者声明“完全免费，仅供学习交流，严禁商用”。本项目保留其作者署名、来源链接与免责声明，仅作免费、非商业的学习交流整合；内置曲库及其中乐谱版权归各原制谱者所有 |
| **Basic Pitch 0.4.0 ONNX 模型与推理后处理** | Spotify AB · https://github.com/spotify/basic-pitch | Apache License 2.0；许可与 NOTICE 见 `licenses/basic_pitch/`；模型 `assets/models/basic_pitch/nmp.onnx`。本项目与 Spotify 无关联、未获其背书 |
| **Demucs 4.1.0 / htdemucs 权重** | Meta Platforms, Inc. and affiliates · https://github.com/adefossez/demucs | MIT License；许可见 `assets/models/demucs/LICENSE`；权重文件 `955717e8-8726e21a.th` 与 `htdemucs.yaml` 用于本机人声/低音/伴奏分离 |
| **PyTorch 2.15.0 (CPU)** | Meta Platforms, Inc. and contributors · https://pytorch.org | BSD-3-Clause（随 PyInstaller 打包） |
| **MuScriptor 公共转谱服务** | Kyutai / Mirelo · https://muscriptor.kyutai.org | 仅作为第三方在线服务被调用；本项目不包含其服务器代码或模型。免费服务可能限流；本项目与 Kyutai、Mirelo 无关联、未获其背书 |

## 主要运行依赖

| 依赖 | 许可 |
|---|---|
| onnxruntime | MIT |
| numpy、scipy | BSD-3-Clause |
| pretty_midi、mido | MIT |
| yt-dlp | Unlicense |
| imageio-ffmpeg（内含 FFmpeg 二进制） | imageio-ffmpeg 为 BSD；FFmpeg 按其构建许可（GPL/LGPL）分发，详见其随包文件 |
| Pillow | MIT-CMU / HPND |
| pywebview | BSD-3-Clause |
| keyboard、pyautogui、psutil | MIT / BSD-3-Clause / BSD-3-Clause |
| pywin32 | PSF License |
| PyInstaller | GPLv2 with bootloader exception（仅作打包工具与运行时装载器） |
| julius、torchaudio 等 Demucs 依赖 | 各自原许可（MIT / BSD） |

各依赖的完整许可文本请查阅其发行包；如你是下游分发者，请以实际打包的版本为准。

## 社区曲库与内容

- 内置约 1574 首可解析的 SkyStudio 曲谱来自 SkyAutoMusic 社区曲库，版权归原制谱者所有；本项目**不主张对这些乐谱拥有版权，也不将其纳入 MIT/Apache-2.0 双许可**。
- 这些曲谱随软件以“现状”提供，仅供个人学习、免费交流，不得用于商业用途。如权利人希望移除某首曲谱，请在本仓库提交 Issue 或联系维护者，我们会尽快处理。
- 用户通过链接或本地文件转出的琴谱由用户自行确认来源与授权；软件不附带任何商业音乐录音。

## 研究与设计致谢（非代码依赖）

- **SkyMusicPlay-for-Windows**（windhide，205★）与 **SkyMusicPlay Lite**（Whitewind0987，27★）在按键消息、兼容性与后台演奏实现方面提供了公开参考，启发了我们对 Win32 后台输入与同键重触发问题的研究。
- **Sky Auto Player**（[pumni/Sky-Auto-Player](https://github.com/pumni/Sky-Auto-Player)，GPL-3.0）：公开资料研究；高精度计时、和弦批量输入、按住时长、试播诊断与失焦保护等演奏引擎设计方向给我们提供了参考。
- **LightMeetsPiano**（[StillMisty/LightMeetsPiano](https://github.com/StillMisty/LightMeetsPiano)，Apache-2.0）：公开资料研究；失焦自动暂停并松开按键的焦点保护、透明悬浮窗进度/倍速控制、全局热键与托盘交互等产品设计方向给我们提供了参考。
- **SkyAutoPianoCpp / Sky Auto Piano 2**（[NullVoid780/SkyAutoPianoCpp](https://github.com/NullVoid780/SkyAutoPianoCpp)，MIT；原作者 HerokeyVN、NullVoid780）：公开资料研究；长按模式（适配小提琴/极光人声等持续音乐器）、Lite/Strict 两档计时、多格式输入（JSON/TXT/SkySheet/ABC/MIDI）、歌单与速度控制等产品方向给我们提供了参考。
- **SMAP（Sky-MusaAutoPlay）**（[LangHingA/Sky-MusaAutoPlay-SMAP-](https://github.com/LangHingA/Sky-MusaAutoPlay-SMAP-)，GPL-3.0）：公开资料研究；多轨工程、曲库/收藏管理与游戏内练习等产品设计方向给我们提供了参考。
- **Youcomposer/SkyAutoMusic**（[Youcomposer/SkyAutoMusic](https://github.com/Youcomposer/SkyAutoMusic)，MPL-2.0）：公开资料研究；轻量文本谱播放脚本的设计思路给我们提供了参考。
- **Sky Music Nightly / genshin-music**（[Specy/genshin-music](https://github.com/Specy/genshin-music)，AGPL-3.0）：社区制谱、编辑与练习工具的公开生态参考；未复制其代码或素材。
- **skystudio-decrypt**（[bilibiliales/skystudio-decrypt](https://github.com/bilibiliales/skystudio-decrypt)，MIT）：Sky Studio 加密谱兼容/预览工具方向的公开参考；未复制其代码或素材。
- **Sky1984 Sheets Collection**（[Ai-Vonie/Sky1984-Sheets-Collection](https://github.com/Ai-Vonie/Sky1984-Sheets-Collection)，自定义曲库集合，GitHub 标注 NOASSERTION）：大型社区曲库的组织方式参考；未复制其曲谱或素材。
- **vv314/sky-piano**（[vv314/sky-piano](https://github.com/vv314/sky-piano)，仓库未声明 LICENSE）：网页练谱/播放方向的早期公开探索；仅作生态致谢，未使用其代码或素材。
> 上述 GPL/AGPL/MPL/无许可或自定义许可项目仅用于公开资料、架构与产品思路研究；本项目未复制其源代码、未将其作为代码依赖，亦未改变其各自许可。具体可独立实现的设计建议见项目内部研究记录。

- 感谢 MuScriptor、Basic Pitch、Demucs、muscriptor2sky、SkyAutoMusic 等开源项目与社区作者。
- 特别感谢所有在真实《光·遇》环境中提供测试反馈、帮助我们定位同键冷却与转谱质量问题的朋友们。

## 与游戏方的关系

本项目为第三方开源工具，与 thatgamecompany、网易、FeverGames 及《光·遇》官方均无关联、未获其背书。请遵守游戏用户协议，仅用于个人学习、娱乐与非商业交流，勿用于破坏游戏公平性。
