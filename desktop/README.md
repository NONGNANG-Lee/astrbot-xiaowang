# AstrBot 桌面版构建说明

本目录是公开的 Windows x64 桌面宿主构建文件，当前内核版本为 AstrBot 4.30.5，桌面程序版本为 1.1.0

日常用户直接使用 GitHub Release 中的 `AstrBotDesktop-1.1.0-win-x64-Setup.exe`。安装程序不会包含任何 QQ 登录、B 站 Cookie、OpenID、账本、知识库或本机配置

从源码构建需要 Windows 10 22H2 或更高版本、.NET Framework 4.8、PowerShell 7、Inno Setup 7，以及已签名的 WebView2 和 VC++ 运行时安装包。构建目录必须是空白的公开构建树，不能复制 `%LOCALAPPDATA%\\AstrBotDesktop\\data`

后端内核来自 AstrBot v4.30.5，源码包作为 Release 资产提供
