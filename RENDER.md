# 部署到 Render

本仓库已包含 **`Procfile`**、**`runtime.txt`**、**`render.yaml`**（可选），可按下面步骤在 [Render](https://render.com) 上运行。

## 1. 准备仓库

将代码推送到 GitHub / GitLab / Bitbucket（Render 从仓库拉取并构建）。

## 2. 新建 Web Service

1. 登录 [Render Dashboard](https://dashboard.render.com)
2. **New** → **Web Service**，选择本仓库
3. 配置示例：
   - **Runtime**：Python 3（会读取 `runtime.txt`）
   - **Build Command**：`pip install -r requirements.txt`（通常已自动识别）
   - **Start Command**：`gunicorn --bind 0.0.0.0:$PORT --workers 1 wsgi:app`  
     （与 `Procfile` 一致；**SQLite 请保持 `--workers 1`**，避免多进程锁库）
4. **Instance type**：Free 即可试用；生产建议付费档

## 3. 环境变量（必配）

在 Web Service → **Environment** 中添加：

| 变量 | 说明 |
|------|------|
| `SECRET_KEY` | 长随机字符串，**必填**，用于会话加密 |
| `FLASK_DEBUG` | `0`（生产勿开调试） |
| `SESSION_COOKIE_SECURE` | `1`（Render 为 HTTPS，建议开启） |
| `DEFAULT_ADMIN_PASSWORD` | 首次创建的 `admin` 密码，**务必改成强密码** |
| `REGISTRATION_INVITE_CODE` | 可选；留空则关闭登录页自助注册 |
| `AUTO_CREATE_ADMIN` | `1` 表示若库中无管理员则自动创建（默认 `admin`） |

Render 会自动注入 **`PORT`**，无需手动设置。

可选：

| 变量 | 说明 |
|------|------|
| `DEFAULT_ADMIN_USERNAME` | 默认管理员用户名，默认 `admin` |
| `INVENTORY_DB_PATH` | 数据库文件绝对路径（见下文持久化） |

## 4. SQLite 数据持久化（重要）

Render 免费实例的**本地磁盘在重启/重新部署后可能清空**。若要用 SQLite 长期保存数据：

1. 在 Web Service → **Disks** → **Add Disk**
2. 例如挂载路径：`/var/data`，容量按需要选择
3. 添加环境变量：  
   `INVENTORY_DB_PATH=/var/data/inventory.db`
4. 重新部署一次；`wsgi.py` 会在启动时 `init_db()` 在目标路径建库

未挂盘时，数据库会在默认路径（项目目录下 `inventory.db`），**不适合**作为长期生产存储。

## 5. 使用 Blueprint（可选）

若使用仓库根目录的 **`render.yaml`**：

- **New** → **Blueprint** → 连接仓库，按向导创建  
- 将 `SECRET_KEY`、`DEFAULT_ADMIN_PASSWORD` 等在控制台补全（`sync: false` 的变量需手动填）

部署前可按需编辑 `render.yaml` 中的 `plan`、磁盘等。

## 6. 部署后

- 打开 Render 提供的 `https://xxx.onrender.com`
- 使用 `DEFAULT_ADMIN_USERNAME` / `DEFAULT_ADMIN_PASSWORD` 登录（若已自动创建管理员）
- 在系统内 **授权用户**（管理员）可创建其它账号，不依赖外站注册说明

## 7. 打包 zip 上传（非 Git）

若不用 Git，仅上传 zip：

1. 本地解压后同样需能通过 **Docker** 或 **Render 不直接支持纯 zip**——**推荐仍用 Git 连接 Render**。  
2. 若必须离线交付：解压到自有服务器后，用本仓库的 `DEPLOY.md`（Nginx + Gunicorn）部署；Render 侧仍以 Git 为准。

---

更多通用生产变量见项目根目录 **`.env.example`**。
