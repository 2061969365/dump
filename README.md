# dump — Katabump Auto Renew

自动续期 Katabump 服务器。使用 **Camoufox（反指纹浏览器）+ Playwright** 在 GitHub Actions 上通过 Cloudflare Turnstile，自动处理 Renew 弹窗内的 ALTCHA（PoW 本地计算点击）。

## 配置 GitHub Secrets

在仓库的 **Settings → Secrets and variables → Actions** 中添加：

| Secret 名称 | 是否必填 | 说明 |
|---|---|---|
| `USERS_JSON` | 是 | 账号密码 JSON |
| `HTTP_PROXY` | 否 | 代理地址，格式 `http://user:pass@host:port` 或 `socks5://host:port`（设置了会优先使用，否则走 WARP） |
| `TG_BOT_TOKEN` | 否 | Telegram Bot Token |
| `TG_CHAT_ID` | 否 | Telegram Chat ID |

### USERS_JSON 格式

支持三种格式（键名兼容 `username` 或 `email`）：

1. **数组**（多账号）：
   ```json
   [{"username": "user1@example.com", "password": "pass1"}, {"username": "user2@example.com", "password": "pass2"}]
   ```
2. **带 `users` 键的对象**：
   ```json
   {"users": [{"username": "user1@example.com", "password": "pass1"}]}
   ```
3. **单个对象**：
   ```json
   {"username": "user1@example.com", "password": "pass1"}
   ```

## 本地运行

```bash
python -m pip install "camoufox[geoip]"
python -m camoufox fetch
USERS_JSON='[{"username":"xxx","password":"xxx"}]' xvfb-run python3 action_renew.py
```

## Schedule

默认每天 `06:05 UTC`（北京时间 `14:05`）执行一次，也可在 Actions 页面手动 `Run workflow`，或 push 到 main 触发。
