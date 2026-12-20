# QQ 群聊提示词收集器

从本机 QQ 的本地数据库里，**只读**筛选你选定群聊中的「跑图提示词」，按天输出成文件（默认 md）。

- 不联网、不上传任何数据；只读取本机 QQ 的本地文件。
- 只处理自己的账号数据。
- 第一次运行需要 QQ 正在运行并已登录。

## 功能

- **起始日期**：界面可点小日历选「最早时间」，点「开始运行」后只扫该日期至今；改日期会重置断点，下次跑覆盖那段历史（清空=不限日期）
- **解码**：兼容一条消息里多个 `40800` 元素（图片 + @ + 正文混合），把正文合并后交给规则
- **自动更新**：启动时静默查 GitHub Releases；发现新版本弹窗询问「立即更新 / 发布页 / 稍后」。选立即更新会下载 zip、解压到临时目录、等程序退出后自动替换并重启；没权限时提示打开发布页手动更新。
- **界面**：CustomTkinter 现代圆角卡片 + 默认暗色护眼主题（右上角「浅色模式 / 暗色模式」可切换）
- **选群聊**：勾选框列表（点整行即可勾选，不用按 Ctrl）+ 搜索框过滤 + 已选计数
- **识别规则外置**：首次运行会在程序目录下 `_data\` 生成带注释的 `rules.toml` 和 `RULES.md`；
  界面底部有「编辑规则」「规则说明」两个入口。词表 / 阈值 / 权重 / 开关都能改，改坏了自动回退默认规则。
  `RULES.md` 里附了一段可直接粘贴给自己 AI 的修改模板。
- **输出格式多选**（默认只勾 `md`）：
  - `md` 放在输出目录根：`<输出目录>\YYYY-MM-DD.md`
  - 其他格式放各自子目录：`txt\`、`csv\`、`xlsx\`、`jsonl\`、`html\`
  - `html` 是单文件网页（可搜索、一键复制提示词）；`jsonl` 一行一条 JSON（方便脚本/AI 处理）
- 自动检测 QQ 安装目录、数据目录（Tencent Files）与账号；检测不到可手动选择。

## 使用

1. 保持 QQ 在线并登录。
2. 双击 `QQPromptCollector.exe`。
3. 确认自动检测出来的数据目录 / QQ 号（不对就点「选择」/「重新检测」）。
4. 选输出目录，勾选要的输出格式，点「开始运行」。
5. 第一次会弹勾选框让你选要监听的群聊（群列表来自你的 QQ）；之后可以用「选择群聊…」改。
6. 等待它解密、扫描、写文件；结果在输出目录里，按天命名，按群分组排列。

> 抓数据库口令那一步如果几秒没反应：在 QQ 里点开任意一个群聊窗口或「消息管理器」即可触发。

## 工作文件（跟随程序包：`程序目录\_data\`）

- **数据放在程序解压目录下的 `_data` 子目录**，不写 C 盘；删除程序包即删除全部数据
- 首次运行检测一次旧 `%LOCALAPPDATA%\QQPromptCollector`：确认是本程序数据后复制配置/规则/归档/断点到 `_data`，然后删除旧目录；检测后写标记，之后永不检测、静默处理（快照不复制，下次运行重新生成）
- 界面底部显示明文快照大小与存放路径，并可点「删除快照」；删除前会提醒下次运行会重新生成（约 15~30 秒）。
- `config.json`：界面设置（主题、数据目录、账号、输出目录、已选群聊、输出格式、**窗口大小与位置**）——勾选后立刻保存
- `rules.toml` / `RULES.md`：识别规则与说明
- `work\nt_msg_plain.db`：解密后的临时副本（约 3GB），可以随时删，下次运行会重新生成
- `work\prompt_records.jsonl`：已收提示词的内部归档（删了不影响以后的新记录；同一天有新命中时会按天重写 md）
- `work\state.json`：每个账号的扫描断点（last_rowid）

## 说明

- 识别规则偏「宁可少收，不要错收」：英文提示词、中文长描述提示词、权重写法、booru tag 等都在识别范围内；太短（英文字母少于 20 个）的直接丢弃。
- 只支持 Windows；只在 QQ NT 9.9.x 上实测过，QQ 大版本更新可能失效。
- 未做代码签名，SmartScreen / 杀软可能提示未知发布者，需自行放行。
- 自动更新只访问 GitHub 公开 API 与 Release 资源，不上传本机数据；版本来源是 GitHub Releases 的最新版。

## 开发

- Python 3.12（tkinter / CustomTkinter）
- 依赖：`frida`、`cryptography`、`cffi`、`customtkinter`、`openpyxl`
- 打包：
  `pyinstaller --windowed --name QQPromptCollector --collect-all frida --collect-all cryptography --collect-all cffi --collect-all customtkinter --collect-all openpyxl --collect-all et_xmlfile --collect-all darkdetect --icon icon.ico --add-data "icon.ico;." main.py`
