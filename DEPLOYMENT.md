# 部署示例

以下示例使用 systemd 运行 Flask，并用 Nginx 反代到 `/gen/`。示例中的域名、路径、用户名和密码请替换成自己的。

## 1. 安装依赖

```bash
cd /opt/imggen-studio
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

## 2. systemd

`/etc/systemd/system/imggen.service`：

```ini
[Unit]
Description=imggen studio
After=network-online.target

[Service]
Type=simple
WorkingDirectory=/opt/imggen-studio
Environment=AUTODL_HOST=your-instance.example.com
Environment=AUTODL_PORT=39085
ExecStart=/opt/imggen-studio/.venv/bin/python app.py
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
```

```bash
systemctl daemon-reload
systemctl enable --now imggen
systemctl status imggen
```

应用默认监听 `127.0.0.1:18700`。

## 3. Nginx

```nginx
server {
    listen 80;
    server_name your-domain.example.com;

    location /gen/ {
        auth_basic "imggen";
        auth_basic_user_file /etc/nginx/.htpasswd-gen;
        proxy_pass http://127.0.0.1:18700/;
        proxy_http_version 1.1;
        proxy_set_header Host $http_host;
        proxy_read_timeout 300s;
        proxy_send_timeout 300s;
        client_max_body_size 50m;
    }
}
```

创建密码文件：

```bash
htpasswd -c /etc/nginx/.htpasswd-gen your-user
nginx -t && systemctl reload nginx
```

## 4. 更新

```bash
cd /opt/imggen-studio
git pull
systemctl restart imggen
```

前端是单文件，更新后浏览器强制刷新（Ctrl+F5）即可。

## 注意

- 不要把 `.env`、`data/`、`out/` 提交到仓库。
- 应用没有内置登录体系，公网暴露前务必在 Nginx 层加认证，或只允许内网 / VPN 访问。
- 生成端（ComfyUI 与模型）需要单独准备，不属于本仓库。
