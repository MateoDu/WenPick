# 拾文 · WenPick

<p align="center">
  <img src="assets/icon-128.png" width="96" alt="拾文 Logo">
</p>

> **一页十篇，拾文成集。**
> 一款本地运行的微信公众号文章提取与归档工具。

[English](README.en.md) | 简体中文

拾文（WenPick）是一个 Windows 桌面工具：自动读取本机微信会话凭证，拉取公众号**全部历史文章清单**，在表格中浏览、搜索、排序、勾选，随后下载正文并导出为 Excel / CSV / JSON。无需服务器，不上传数据，所有内容保存在本机。

---

## ✨ 功能特性

- **免抓包、免证书**：自动扫描微信 PC 版本地文件，提取接口凭证（`uin` / `key` / `pass_ticket`）
- **全量历史列表**：按每页 10 篇分页拉取，直到公众号最早的文章
- **文章工作台**：表格展示标题 / 发布时间 / 作者，支持关键词搜索、点击表头排序、批量勾选
- **正文下载**：HTML / Markdown / TXT 三种格式；有有效密钥时保留完整排版与图片链接，无密钥时自动降级为摘要文本
- **增量抓取**：再次运行只拉新文章，遇到已入库内容自动停止
- **多格式导出**：Excel（倒序 / 正序双工作表）、CSV（UTF-8 BOM）、JSON
- **本地优先**：SQLite 存储，断点续传，全程不上传任何数据
- **两种界面**：图形界面 + 命令行

## 🔧 工作原理

```
① 在微信里打开目标公众号的任意一篇文章
        │  微信客户端把 uin / key / pass_ticket 附加到 URL 并写入本地文件
        ▼
② 拾文扫描 %APPDATA%\Tencent\xwechat 相关的最近文件，提取并验证凭证
        │
        ▼
③ 调用 mp.weixin.qq.com/mp/profile_ext?action=getmsg 分页接口
        │  每页 10 篇，返回 general_msg_list（标题 / 时间 / 链接 / 作者 / 摘要）
        ▼
④ 写入本地 SQLite → 表格展示 → 搜索 / 排序 / 勾选 → 下载正文 / 导出清单
```

- 凭证来自**本机已登录的微信会话**，有效期约 1 小时；过期后重新在微信打开一篇文章即可刷新
- 工具只读取本地文件，凭证仅用于请求微信官方接口，不会发送到任何第三方
- 无有效密钥时仍可：浏览已有数据、导出清单、下载摘要文本

## 📦 安装与运行

### 方式一：直接使用（推荐）

前往 [Releases](https://github.com/MateoDu/WenPick/releases) 下载最新的 `WenPick-v1.3.0-win64.exe`（即拾文），双击运行。单文件，无需安装 Python。

### 方式二：源码运行

```bat
git clone <本仓库地址>
cd shiwen
pip install -r requirements.txt
python gzh_extractor.py
```

或双击 `启动.bat`。

## 🚀 使用说明

1. **解析公众号**：粘贴目标公众号任意一篇文章的链接 → 点「解析」
2. **获取密钥**：在微信里点开这篇文章，停留 3–5 秒；回到工具点「获取密钥」
3. **抓取列表**：设置间隔与最大页数 → 点「开始抓取列表」
4. **浏览与筛选**：
   - 搜索框实时过滤（标题 / 作者 / 日期）
   - 点击「发布时间」或「标题」表头切换排序（▼ 降序 / ▲ 升序）
   - 点击行首 ☐ 勾选，支持全选 / 反选 / 清空
5. **下载正文**：选择格式（HTML / Markdown / TXT）→ 点「下载选中文章」，保存到 `downloads\公众号名\`
6. **导出清单**：Excel / CSV / JSON，保存到 `exports\`

## 🧰 命令行

```bat
:: 抓取并导出 Excel
python gzh_extractor.py --cli --url "https://mp.weixin.qq.com/s/xxxx" --out exports\文章列表.xlsx

:: 只扫描本机凭证
python gzh_extractor.py --cli --scan-only

:: 指定 biz、间隔、页数
python gzh_extractor.py --cli --biz MzIyMjYyNDY3OQ== --delay 2.5 --max-pages 200 --out out.xlsx

:: 从已有 JSON 导入（不联网）后导出
python gzh_extractor.py --cli --biz <biz> --import-json 旧清单.json --out out.xlsx
```

## 📁 目录结构

```
shiwen/
├─ gzh_extractor.py    主程序（GUI + CLI）
├─ wxkey.py            微信本地凭证提取
├─ wxapi.py            profile_ext/getmsg 接口客户端
├─ store.py            SQLite 存储
├─ exporters.py        CSV / XLSX / JSON 导出
├─ downloader.py       正文下载（HTML / Markdown / TXT）
├─ 启动.bat            双击启动 GUI
├─ requirements.txt    运行依赖
├─ build_exe.bat       打包 exe
├─ data/               本地数据（文章库、设置，已 gitignore）
├─ exports/            导出的清单（已 gitignore）
└─ downloads/          下载的文章正文（已 gitignore）
```

## ❓ 常见问题

| 现象 | 处理 |
|---|---|
| 找不到任何凭证 | 先在微信里**点开该公众号的一篇文章**并停留几秒，再点获取密钥 |
| 密钥验证失败 / `no session` | 密钥过期，重新打开文章再获取 |
| 返回非 JSON / 环境异常 | 触发风控，等待 10–30 分钟后重试，或把请求间隔调大 |
| 下载内容只有摘要 | 当前密钥无效，正文下载自动降级；刷新密钥后可获取完整排版 |
| 抓取被频率限制 | 把「请求间隔」调到 3–5 秒，或稍后再试 |
| 想抓别人的号 | 只需在本机微信打开该号的一篇文章，不需要关注，也不需要对方授权 |

## ⚠️ 免责声明

本项目仅供个人学习与内容备份使用。请遵守微信平台规则与相关法律法规，尊重原作者版权；因使用不当产生的后果由使用者自行承担。

## 📄 License

本项目采用 [MIT License](LICENSE) 开源。

```
MIT License
Copyright (c) 2026 Mutu_Du
```

你可以自由使用、修改、分发（包括商业用途），只需保留版权声明与许可声明。
