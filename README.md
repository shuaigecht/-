# 库存管理网站（可直接运行）

一个基于 Flask + SQLite 的轻量库存管理系统，包含：

- 用户登录（默认管理员账号）
- 用户注册（可选：环境变量 `REGISTRATION_INVITE_CODE` 开放自助注册）
- 管理员在系统内「授权用户」直接创建账号（登录后顶栏，与修改密码并列）
- 用户修改自己的密码
- 商品增删改查
- 商品支持仓库（可自定义仓库名）
- 商品列表支持按仓库筛选
- 商品支持颜色字段
- 销售商品（自动扣减库存）与销售退货（恢复库存并记录金额）
- 关键词搜索（名称 / 分类 / 颜色）
- 商品数据导出 Excel（.xlsx）
- 库存加减变动记录
- 变动记录按日期筛选并导出 Excel

## 本地运行

1. 安装依赖

```bash
python3 -m pip install -r requirements.txt
```

1. 启动服务

```bash
python3 app.py
```

1. 浏览器访问

`http://127.0.0.1:5000`

## 生产环境配置（必看）

项目支持通过环境变量配置关键安全项，参考 `.env.example`：

- `SECRET_KEY`：生产必须改成随机长字符串
- `FLASK_DEBUG=0`：生产关闭调试模式
- `SESSION_COOKIE_SECURE=1`：HTTPS 环境建议开启
- `DEFAULT_ADMIN_PASSWORD`：首次自动创建管理员密码，务必修改
- `INVENTORY_DB_PATH`：数据库文件路径
- `REGISTRATION_INVITE_CODE`：设置后开放自助注册；与注册页「注册授权码」一致；留空则关闭注册

完整服务器部署步骤见 `DEPLOY.md`。**部署到 Render 云主机**见 `RENDER.md`（含 `Procfile` / `runtime.txt`）。

## 默认登录账号

- 用户名：`admin`
- 密码：`123456`

