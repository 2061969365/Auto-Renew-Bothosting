# 🚀 Bot-hosting 自动续期（GitHub Actions）

基于 GitHub Actions 的自动化脚本，定时登录 [Bot-hosting](https://bot-hosting.net) 并续期免费服务。

> ⚠️ 站点有 Cloudflare Turnstile，机房 IP 可能过不了验证，建议使用干净的住宅/移动代理（`NODE_LINK`）。

## 🔐 Secrets 配置

| Secret 名称 | 是否必填 | 说明 |
|---|---|---|
| `EMAIL` | ✅ 必填 | 登录和通知使用的邮箱 |
| `PASSWORD` | ✅ 必填 | 登录密码（控制台右上角头像里设置） |
| `NODE_LINK` | ❌ 可选 | 代理链接（`vless://` `vmess://` `trojan://` `hysteria2://` `tuic://` `anytls://` `socks5://`） |
| `TG_BOT_TOKEN` | ❌ 可选 | Telegram Bot Token（用于通知） |
| `TG_CHAT_ID` | ❌ 可选 | Telegram Chat ID |

## 部署

1. Fork 本项目，在 Actions 菜单允许工作流。
2. 在 `Settings` → `Secrets and variables` → `Actions` 添加上面的 secrets。
3. 手动运行一次工作流，确认日志出现 `✅ 登录成功, 已到达账单页`。
4. 按服务到期时间调整 `renew.yml` 里的 cron。

## 本次修复内容

- 登录流程适配新版两段式表单：先填邮箱点 `Continue with email`，再填密码 + Turnstile，最后点 `Sign in`。
- 修正登录成功判断：`/a/billings` 会 308 跳到 `/dash/billings`，旧代码用 `"/a/billings" in url` 永远为假，导致登录成功也报“登录失败”。
- 续期弹窗改为适配 `#renew-dialog`（`div[role="dialog"]` 仍兼容），并识别站点返回的 `Automatic renewals are not allowed`。
- 到期日期支持 `2026/11/27`、`11/27/2026`、`27 Nov 2026`、`Nov 27, 2026` 等格式。
- 倒计时不再依赖 `Renew in` 文案，直接识别 `HH:MM:SS`。
- 代理自动检测：`IS_PROXY=true` 但本地端口不通时自动回退直连；新增 `requests[socks]` 支持 SOCKS5。
- 失败时自动保存截图并作为 artifact 上传，方便排查。

## 注意事项

- 站点可能对自动化续期返回 `Automatic renewals are not allowed. Renew from your own browser.`，这是服务端策略，脚本会如实通知，无法在客户端绕过。
- 自动续期不代表可以无底线薅羊毛，不建议多账号。
- cron 时间不一定准确，可在 Actions 设置里暂停/开启来调整。

## ⚠️ 免责声明

- 本程序仅供学习交流，非盈利目的，转载须注明来源。
- 使用本程序须遵守部署服务器所在地、所在国家和用户所在国家的法律法规，作者不对使用者的不当行为负责。
