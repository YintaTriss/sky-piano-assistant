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
- 感谢 MuScriptor、Basic Pitch、Demucs、muscriptor2sky、SkyAutoMusic 等开源项目与社区作者。
- 特别感谢所有在真实《光·遇》环境中提供测试反馈、帮助我们定位同键冷却与转谱质量问题的朋友们。

## 与游戏方的关系

本项目为第三方开源工具，与 thatgamecompany、网易、FeverGames 及《光·遇》官方均无关联、未获其背书。请遵守游戏用户协议，仅用于个人学习、娱乐与非商业交流，勿用于破坏游戏公平性。
