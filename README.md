# PyMonitor Tech 4.0 (独立开发 Alpha)

这是从零独立制作的 4.0 初始可运行版本，不会覆盖 PyMonitor Tech 3.0。

## 当前包含
- Flask 管理后台与管理员登录
- HTTP / HTTPS / TCP / Ping 检测
- SQLite 检测记录与故障事件
- 每个监控项目独立 IANA 时区，新项目默认 `Asia/Shanghai`
- UTC Unix 时间戳存储，按项目时区显示
- 详情页历史检测记录、时间范围筛选和分页（每页 100 条）
- Telegram 故障/恢复通知
- 深色响应式界面、横向状态条视觉基础
- Dockerfile、Gunicorn 单 Worker 运行方式

## 重要的 Alpha 限制
1. 本版本没有读取 3.0 内部源码，故障事件逻辑是独立实现，不能视为与 3.0 等价。
2. 监控项目按各自 `interval_seconds` 独立安排检测；调度器每 5 秒检查到期项目。
3. 首页历史条目前为视觉占位，下一阶段会接入真实最近检测记录。
4. 目前没有自动数据库备份/恢复界面；上线前请自行备份 SQLite 文件。
5. 多 Worker 不支持；请保持 Gunicorn `--workers 1`。
6. 这是第一阶段开发版本，必须完成后续测试后再用于重要生产监控。

## 本地运行
```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
export SECRET_KEY="$(python -c 'import secrets; print(secrets.token_hex(32))')"
export ADMIN_USER=admin
export ADMIN_PASSWORD='请设置强密码'
export DATA_DIR="$PWD/data"
python main.py
```
访问 `http://127.0.0.1:3000`。

默认账号来自环境变量：`ADMIN_USER` / `ADMIN_PASSWORD`。首次初始化后，密码保存在数据库哈希中；之后修改环境变量不会自动重置现有密码。

## Docker
```bash
docker build -t pymonitor-tech-4 .
docker run -d --name pymonitor4 -p 3000:3000   -e SECRET_KEY='替换为随机长密钥'   -e ADMIN_USER=admin   -e ADMIN_PASSWORD='替换为强密码'   -e CHECK_INTERVAL=60   -e TELEGRAM_BOT_TOKEN=''   -e TELEGRAM_CHAT_ID=''   -v pymonitor4-data:/app/data   --restart unless-stopped pymonitor-tech-4
```

## 环境变量
- `PORT`：监听端口，默认 3000
- `DATA_DIR`：数据目录，默认项目目录下 `data`
- `DB_PATH`：数据库完整路径，可选
- `SECRET_KEY`：Flask 会话密钥，生产必须设置
- `ADMIN_USER`：首次初始化管理员用户名，默认 admin
- `ADMIN_PASSWORD`：首次初始化管理员密码，默认 ChangeMe123!
- `CHECK_INTERVAL`：全局调度周期，默认 60 秒，最低 30 秒
- `REQUEST_TIMEOUT`：默认请求超时，默认 12 秒
- `TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID`：可选 Telegram 通知
- `RUN_SCHEDULER=0`：关闭内置检测线程（仅用于测试/特殊运行）

## 数据与时区
数据库记录使用 Unix UTC 时间戳；页面按监控项目的 IANA 时区转换。更改项目时区只改变显示，不应对历史时间戳加减小时。

## 监控类型
- HTTP/HTTPS：填写完整 URL
- TCP：填写 `hostname:port`
- Ping：填写主机名或 IP；容器需安装 ping 工具

## 安全
首次登录后请立即修改密码，并设置随机 `SECRET_KEY`。不要把 Telegram Token 或密码提交到 Git 仓库。
