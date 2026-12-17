# 贡献指南 / Contributing

感谢你愿意改进 Sky弹琴助手！参与前请先阅读 README 与 THIRD_PARTY_NOTICES。

## 开发环境
- Windows 10/11 x64；Python 3.13（推荐使用 `.venv`）
- 运行/构建依赖见 requirements.txt；测试依赖见 requirements-dev.txt
- 可选：Node.js（仅前端语法检查/UI 自动化测试使用）

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -U pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest -q
```

## 分支与提交规范
- 从 `main` 创建主题分支：`feat/…`、`fix/…`、`docs/…`、`refactor/…`、`test/…`
- 提交信息采用 Conventional Commits：
  `<type>(<scope>): <简短说明>`，如 `fix(player): keep paused state after seeking`
  type：feat / fix / docs / test / refactor / perf / chore / ci；scope 可选 `player`、`arrangement`、`library`、`ui`、`ci`、`docs`。
- 一个提交只做一件事；不要提交生成物、个人配置、缓存、音频文件或密钥。
- 如包含 UI 改动，请附截图或录屏；如涉及转谱/编曲效果，请附**匿名化**的测试音频片段或可复现的步骤与参数。

## Pull Request 检查清单
- [ ] 已运行相关测试；说明新增/修改的行为及测试覆盖
- [ ] `node --check web/app.js` 通过（前端改动）
- [ ] 不包含 `.venv/`、`build/`、`dist/`、`release/`、个人数据、版权不明音频
- [ ] 更新了 CHANGELOG.md 的 Unreleased 或相应版本条目
- [ ] 涉及第三方素材/模型时，已更新 THIRD_PARTY_NOTICES.md 并确认许可兼容
- [ ] 遵循行为准则；对 AI 辅助生成的代码请自行审查并承担质量责任

## 报告问题
请使用 Issue 模板，至少提供：软件版本、Windows 版本、输入类型（链接/本地音频/MIDI）、转谱选项（是否人声优先编曲、哪种高音风格）、预期与实际现象、复现步骤与脱敏日志。**请勿上传含个人信息的原始录音、访问令牌、完整用户目录或未公开曲谱。**

## 许可
提交 Pull Request 即表示你同意以 **MIT OR Apache-2.0** 双许可发布你的贡献，并确认你拥有相应权利。不要向仓库提交你无权授权的第三方代码、模型或音频。
