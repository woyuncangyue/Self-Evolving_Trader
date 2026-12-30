# Self-Evolving_Trader 项目长期笔记

- 用户实际运行项目在**另一台 Windows 电脑**，路径 `E:\workspace\trade\Self-Evolving_Trader`，由用户自己执行 `start_trader_conda.bat` 启动，不要代启。
- 本工作区 `E:\workspace\trading\Self-Evolving_Trader` 为代码编辑/同步环境，conda 在 `D:\soft\miniconda3\envs\trader\python.exe`；不要以此推断另一台电脑的目录或 conda 路径。
- 保留 `MULTI_MARKET_ENABLED = True` 与多市场开关；代码保持在 `dev` 分支（2.73）；Ubuntu 一键脚本见 `start_trader_ubuntu.sh`。
- AI 走内置免费通道（`web/.model_cfg.json`，`.gitignore` 忽略），免 API Key；行情为模拟推演，不下单。
