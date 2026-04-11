# Ubuntu 生产部署（Nginx + Gunicorn）

## 1) 服务器准备

- 系统建议：Ubuntu 22.04
- 安全组放行：`22`、`80`、`443`

```bash
sudo apt update && sudo apt upgrade -y
sudo apt install -y python3 python3-venv python3-pip nginx git
```

## 2) 拉取项目

```bash
sudo mkdir -p /var/www
cd /var/www
sudo git clone <YOUR_GIT_REPO_URL> inventory-management
sudo chown -R $USER:$USER /var/www/inventory-management
cd /var/www/inventory-management
```

## 3) 安装依赖并配置环境变量

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

编辑 `.env`，最少修改：

- `SECRET_KEY`：改成随机长字符串
- `FLASK_DEBUG=0`
- `SESSION_COOKIE_SECURE=1`（HTTPS 环境）
- `DEFAULT_ADMIN_PASSWORD`：改成强密码
- `INVENTORY_DB_PATH=/var/www/inventory-management/inventory.db`
- `REGISTRATION_INVITE_CODE`：若需开放自助注册，设为一段强随机字符串，并私下发给可注册用户；留空则关闭注册入口

## 4) systemd 服务

创建 `/etc/systemd/system/inventory.service`：

```ini
[Unit]
Description=Inventory Management Flask Service
After=network.target

[Service]
User=www-data
Group=www-data
WorkingDirectory=/var/www/inventory-management
EnvironmentFile=/var/www/inventory-management/.env
ExecStart=/var/www/inventory-management/.venv/bin/gunicorn -w 2 -b 127.0.0.1:8000 wsgi:app
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
```

启动服务：

```bash
sudo systemctl daemon-reload
sudo systemctl enable inventory
sudo systemctl start inventory
sudo systemctl status inventory
```

## 5) Nginx 反向代理

创建 `/etc/nginx/sites-available/inventory`：

```nginx
server {
    listen 80;
    server_name your-domain.com;

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}
```

启用：

```bash
sudo ln -s /etc/nginx/sites-available/inventory /etc/nginx/sites-enabled/inventory
sudo nginx -t
sudo systemctl reload nginx
```

## 6) 配置 HTTPS（推荐）

```bash
sudo apt install -y certbot python3-certbot-nginx
sudo certbot --nginx -d your-domain.com
```

## 7) 更新发布流程

```bash
cd /var/www/inventory-management
git pull
source .venv/bin/activate
pip install -r requirements.txt
sudo systemctl restart inventory
```
