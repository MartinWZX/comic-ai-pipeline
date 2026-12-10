# Comic AI Pipeline

本地端到端漫画采集与彩译阅读应用：**漫画站自适应采集 → 长图智能切片与 `agy` `image-generator` 串行全彩简体中文重绘 → 本地书架与沉浸式条漫 Web UI**。

## 环境安装

```bash
# 1. 创建虚拟环境并安装 Python 依赖
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# 2. 安装 Playwright Chromium
playwright install chromium

# 3. 构建前端静态产物（FastAPI 单端口托管）
cd frontend && npm install && npm run build && cd ..

# 4. 首次登录 Antigravity CLI（用于调用内置 image-generator）
agy login
```

## 环境自检

```bash
python -m backend.cli doctor
```

## 站点选择器配置与调试

复制 `sites/example_site.yaml` 为你的目标站点配置，先使用 `--dry-run` 验证书名、章节数与第 1 话前 5 张图片 URL（不下载图片）：

```bash
python -m backend.cli crawl --site sites/example_site.yaml --comic-url "https://example.com/comic/1" --dry-run
```

若目标站点需要登录或人机验证，请将站点配置中的 `auth_mode` 设为 `interactive` 并填写 `login_url` 与 `login_required_selector`。首次运行时会弹出有头浏览器供人工登录一次，随后持久化 `sessions/<site_name>_state.json` 复用。

## 常用运行命令

```bash
# 1. 仅采集单本漫画
python -m backend.cli crawl --site sites/example_site.yaml --comic-url "https://example.com/comic/1"

# 2. 串行全彩简体中文重绘（支持按次限额）
python -m backend.cli render --comic <slug> --limit 10

# 3. 断点续跑（跳过已完成页面与已完成切片）
python -m backend.cli resume --comic <slug> --retry-failed

# 4. 点射重绘单页
python -m backend.cli render --comic <slug> --chapter ch_0001 --page 1 --force

# 5. 一键采集 → 重绘 → 启动本地阅读器（遇 429 或达 --limit 后自动启动 Web UI）
python -m backend.cli run-all --site sites/example_site.yaml --comic-url "https://example.com/comic/1" --limit 10 --port 8000

# 6. 查看本地书库状态 / 单独启动阅读器
python -m backend.cli status
python -m backend.cli serve --host 127.0.0.1 --port 8000
```

## 沙箱全链路测试

所有测试运行在 `pytest` 的 `tmp_path` 沙箱中，通过本地 Mock HTTP 站点与 Mock `agy` 子进程验证，零真实配额消耗：

```bash
pytest -v
```
