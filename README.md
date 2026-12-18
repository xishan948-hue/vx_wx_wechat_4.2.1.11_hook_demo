# 微应答 WEB DESK — 功能介绍文档
# WeResponse (微应答) WEB DESK — Feature Overview

交流群telegram： <https://t.me/wxhook9527>

1. 可以接入AI进行，由AI接管，全程代聊。
2. 一对一接入AI，全局接入AI
>>><img width="1510" height="945" alt="image" src="https://github.com/user-attachments/assets/24e24566-2029-416a-b567-f30090cb6dca" />


> 本文档基于 **微应答 WEB DESK（消息中心）** 网页界面整理，提供中英文双语功能说明。  
> This document outlines the core features of **WeResponse (微应答) WEB DESK (Message Center)** based on its web interface, presented in both Chinese and English.

---

## 目录 / Table of Contents

1. [产品概述 / Product Overview](#1-产品概述--product-overview)
2. [工作台与全局控制 / Workspace & Global Controls](#2-工作台与全局控制--workspace--global-controls)
3. [消息收件箱 / Message Inbox](#3-消息收件箱--message-inbox)
4. [对话详情与回复 / Conversation Detail & Reply](#4-对话详情与回复--conversation-detail--reply)
5. [支持的消息类型 / Supported Message Types](#5-支持的消息类型--supported-message-types)
6. [快捷键与交互体验 / Shortcuts & UX Highlights](#6-快捷键与交互体验--shortcuts--ux-highlights)
7. [本地化与隐私安全 / Local Deployment & Privacy](#7-本地化与隐私安全--local-deployment--privacy)

---

## 1. 产品概述 / Product Overview

### 中文
**微应答 WEB DESK** 是一款本地部署的微信消息管理与对话助手 Web 工作台。用户可以在一个集中式界面中实时同步、搜索、查看并回复来自好友、群聊、公众号及外部联系人的消息，同时通过自动化开关提升日常沟通与客服接待效率。

### English
**WeResponse (微应答) WEB DESK** is a locally hosted WeChat message management and conversation assistant web desk. It enables users to sync, search, view, and reply to messages from friends, group chats, official accounts, and external contacts in one unified interface, while streamlining daily communication and customer support through built-in automation toggles.

---

## 2. 工作台与全局控制 / Workspace & Global Controls

位于界面左侧导航栏，提供核心入口与全局自动化开关：  
Located in the left sidebar, providing primary navigation and global automation switches:

| 功能模块 (Feature) | 中文说明 (Chinese Description) | 英文说明 (English Description) |
| :--- | :--- | :--- |
| **消息收件箱** / *Message Inbox* | 集中查看未读消息，导航入口实时显示未读总数角标（如 `86`）。 | Centralized inbox for incoming messages, displaying a live unread count badge (e.g., `86`). |
| **全局自动回复** / *Global Auto-Reply* | 一键开启或关闭全局自动回复功能，适用于无人值守或高峰时段接待。 | One-click toggle to enable or disable automated replies globally during unattended or peak hours. |
| **自动同意好友申请** / *Auto-Accept Friend Requests* | 开启后自动通过新的好友添加请求，减少人工操作。 | Automatically approves incoming friend requests to reduce manual handling. |
| **自动收款** / *Auto-Collect Payments* | 开启后自动接收转账/收款消息，适合商业接待与订单场景。 | Automatically accepts incoming transfers and payments, ideal for business and order workflows. |
| **对话助手状态栏** / *Assistant Menu* | 底部展示当前助手信息（`微 对话助手 · 消息管理`）及更多操作菜单（`···`）。 | Bottom bar showing the assistant profile and a quick options menu (`···`). |

---

## 3. 消息收件箱 / Message Inbox

位于界面中间栏，用于统一管理和快速检索所有会话：  
Located in the middle panel for unified conversation management and quick search:

### 中文
- **统一收件箱**：在一处集中呈现所有收到的消息，底部实时提示 `消息实时同步中`。
- **快速搜索**：内置搜索栏（`搜索联系人或消息`），支持使用快捷键 `Ctrl + K` 快速聚焦并检索联系人或历史消息内容。
- **联系人统计**：顶部显示 `最近消息` 与当前列表联系人总数（如 `153 位联系人`）。
- **多类型会话聚合**：支持同时展示并区分多种微信会话类型：
  - **好友对话**（`wxid_...`）
  - **群聊**（`...@chatroom`）
  - **公众号**（`gh_...`）
  - **企业微信/外部联系人**（`...@openim`）
- **未读提醒**：每个会话卡片展示最新消息时间、发送者与摘要，并以数字角标提示该会话的未读消息数。

### English
- **Unified Inbox**: Aggregates all incoming conversations in one view, with a live `消息实时同步中` (Real-time sync active) status indicator at the bottom.
- **Quick Search**: Built-in search bar to find contacts or messages instantly, accessible via the `Ctrl + K` shortcut.
- **Contact Overview**: Displays the `最近消息` (Recent Messages) label alongside the total number of contacts (e.g., `153 位联系人`).
- **Multi-Type Conversation Support**: Displays and categorizes multiple WeChat conversation types side by side:
  - **Direct Messages / Friends** (`wxid_...`)
  - **Group Chats** (`...@chatroom`)
  - **Official Accounts** (`gh_...`)
  - **External / Enterprise Contacts** (`...@openim`)
- **Unread Badges**: Each conversation item shows the latest timestamp, sender preview, and an unread count badge.

---

## 4. 对话详情与回复 / Conversation Detail & Reply

位于界面右侧主区域，用于查看完整聊天记录并直接发送回复：  
Located in the main right panel for viewing full chat history and sending replies:

### 中文
- **会话头部信息**：展示当前联系人/群聊 ID 与身份标识（如 `微信联系人`）。
- **单会话自动回复开关**：右上角提供独立的 `自动回复` 开关，可针对特定联系人或群聊精细化控制是否启用自动回复。
- **消息流展示**：按时间顺序展示聊天气泡、发送者标识、时间戳以及 `@提醒`、引用回复等互动信息；顶部提供 `最近消息` 提示。
- **消息编辑与发送**：
  - 底部集成输入框（`输入回复内容…`）与 `发送` 按钮。
  - 支持快捷操作：`Enter` 直接发送，`Shift + Enter` 换行。
  - 内置沟通提示文案（`请保持沟通友善、清晰`），辅助规范客服回复。

### English
- **Conversation Header**: Displays the active contact or group ID along with its contact type label (e.g., `微信联系人`).
- **Per-Chat Auto-Reply Toggle**: Includes an individual `自动回复` (Auto-Reply) switch in the top-right corner, allowing granular automation control for specific contacts or groups.
- **Message Stream**: Presents chronological chat bubbles with sender IDs, timestamps, `@mentions`, and quoted replies, accompanied by a `最近消息` indicator at the top.
- **Message Composer**:
  - Features a clean text input area and a prominent `发送` (Send) button.
  - Supports keyboard shortcuts: `Enter` to send and `Shift + Enter` for a new line.
  - Includes a subtle communication guideline reminder (`请保持沟通友善、清晰`).

---

## 5. 支持的消息类型 / Supported Message Types

| 消息类型 (Type) | 中文说明 (Chinese) | 英文说明 (English) |
| :--- | :--- | :--- |
| **文本消息** / *Text* | 完整展示文字内容、链接及 `@提及` 信息。 | Full display of plain text, URLs, and `@mentions`. |
| **图片** / *Image* | 展示图片消息；当本地暂不支持预览时提示 `暂时无法加载预览`。 | Displays image messages, with a fallback notice when preview is unavailable. |
| **表情包** / *Sticker / Emoji* | 渲染表情包或显示 `[表情包]` 占位标识。 | Renders sticker previews or `[表情包]` indicators. |
| **转账** / *Transfer* | 清晰记录转账金额（如 `[转账] ￥20.00`）。 | Clearly logs transfer records and amounts (e.g., `[转账] ￥20.00`). |
| **文件** / *File* | 显示文件类型标签与完整文件名（如 `.docx`、`.doc`）。 | Displays file tags alongside full filenames (e.g., `.docx`, `.doc`). |
| **链接 / 小程序 / 视频号** / *Link / Mini Program / Channels* | 在列表与会话中以 `[链接]`、`[小程序]`、`[视频号]` 标识内容来源。 | Tags rich media items as `[链接]` (Link), `[小程序]` (Mini Program), or `[视频号]` (Channels). |
| **聊天记录** / *Chat History* | 以 `[聊天记录]` 标记合并转发的对话。 | Marks forwarded conversation bundles with `[聊天记录]`. |
| **系统与互动消息** / *System & Events* | 支持显示 `拍了拍`、`撤回了一条消息`、`[系统消息]` 等状态提示。 | Displays system events such as pokes, message recalls, and system notifications. |

---

## 6. 快捷键与交互体验 / Shortcuts & UX Highlights

| 快捷键 / 交互 (Shortcut / Action) | 功能说明 (Chinese) | Description (English) |
| :--- | :--- | :--- |
| `Ctrl + K` | 快速聚焦收件箱搜索框，搜索联系人或消息。 | Focuses the inbox search bar to find contacts or messages. |
| `Enter` | 发送当前输入框中的回复内容。 | Sends the message currently in the composer. |
| `Shift + Enter` | 在回复输入框内插入换行符。 | Inserts a line break without sending the message. |

---

## 7. 本地化与隐私安全 / Local Deployment & Privacy

### 中文
- **本地服务运行**：界面明确标注 **`本地服务 · 仅此设备可访问`**（运行于本地地址，如 `127.0.0.1`），确保聊天数据与管理后台仅限当前设备访问，降低外网暴露风险。
- **实时同步**：持续与本地客户端保持同步，兼顾低延迟消息处理与数据私密性。

### English
- **Local-Only Service**: Clearly marked as **`本地服务 · 仅此设备可访问`** (Local Service · Accessible only on this device, hosted on `127.0.0.1`), ensuring chat data and management controls stay restricted to the local machine to minimize external exposure.
- **Real-Time Sync**: Continuously syncs with the local client, balancing responsive messaging with data privacy.
