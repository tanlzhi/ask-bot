---
cursor:
  subagentId: "bc-2a5bccae-de0c-515c-83ea-bed3810e4e49"
---

# AskBot 小问 · 自有服务器部署和操作手册

这是一个单机试用版：FastAPI、SQLite、中文网页，附完整源码和虚构样例。默认只监听本机，**不需要模型密钥**。首次构建需要拉取 Python 镜像和依赖；运行时默认不调用外部服务。未接入真实业务数据，不执行订单查询、退款或改地址。

## 1. 先跑起来

把 `ask-bot-server.zip` 复制到装有 Docker Engine 和 Docker Compose 插件的服务器，解压后进入目录：

```bash
unzip ask-bot-server.zip
cd ask-bot-server
docker compose up -d --build
```

打开 <http://127.0.0.1:8000/>。服务器在别处时，在自己电脑上建立 SSH 隧道 `ssh -N -L 8000:127.0.0.1:8000 用户名@服务器地址`，再访问同一网址。不要直接开放容器端口到公网。

```bash
docker compose ps
curl -fsS http://127.0.0.1:8000/health
docker compose logs --tail=80 ask
```

健康接口应返回 `{"status":"ok"}`，只确认服务和数据库可读，不代表模型或人工在线。容器每 15 秒检查一次。端口占用时复制 `.env.example` 为 `.env`，设置 `ASK_PORT=18000` 后重新执行启动命令，并相应调整网址及 SSH 隧道的目标端口。

体验路径：

1. 输入“开过的票找不到了，能再下吗？”→ 选择“网页端”→ 应看到发票管理路径；点来源查看《电子发票指引》v3 的对应章节。选择“有用”后刷新，反馈和历史仍在。
2. 输入“下单后多久发货？”→ 返回示例的 48 小时说明与例外。以上均为虚构规则。
3. 点击“转人工”或输入“帮我查订单”→ 显示本地工单号。继续发言只会补充到这张工单。按第 4 节回复或结单；点击“新建对话”再咨询机器人。

## 2. 不使用 Docker

推荐 Python 3.12、SQLite ≥ 3.35。以下为 Linux/macOS 的仓库根目录命令；如系统缺少 venv，先安装对应版本的 venv 组件，例如 Ubuntu 的 `python3.12-venv`。

```bash
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
python -m uvicorn app:app --host 127.0.0.1 --port 8000 --no-access-log
```

前台运行，按 Ctrl+C 停止；常驻请交给服务器进程管理器，用独立低权限用户并固定工作目录。管理命令在另一个终端进入同一目录并激活同一环境。原生方式不会自动读取 `.env`：运行前用 `export` 或进程管理器设置变量。默认数据库为 `data/ask.sqlite3`；指定 `DATA_DIR` 时必须让服务与管理命令使用同一绝对路径。不要多实例共享数据库。

## 3. 换成自己的公开知识和问法

默认仅第一次建库时导入 `examples/`。空库起步须在首次运行服务或管理命令前设置 `SEED_DEMO=0`。已有数据时，修改该变量不会删除或重新填充数据库。导入自有知识后，网页隐藏示例快捷入口；刷新页面即可看到变化。

模板：`examples/knowledge.jsonl`、`examples/history.jsonl`，都是 UTF-8，每行一个完整 JSON 对象。用模板另存为 `imports/knowledge.jsonl` 和 `imports/history.jsonl`，不要把业务数据、密钥或原始聊天放入 `static/`、`examples/` 或版本库。先核验授权、内容冲突和有效期，备份后在低峰操作。

```bash
# Docker：从宿主机通过标准输入导入，无需把文件打包进镜像
docker compose exec -T ask python manage.py kb - < imports/knowledge.jsonl
docker compose exec -T ask python manage.py history - < imports/history.jsonl

# 非 Docker：二选一，直接读取文件
python manage.py kb imports/knowledge.jsonl
python manage.py history imports/history.jsonl
```

**每条命令都是整批替换，不是追加。** 单批校验失败回滚。知识导入成功后会清空问法映射，以防旧意图错误指向新条目；再单独导入审核好的问法。第二批失败时新知识仍然有效、问法保持为空。历史可不导入。撤销某个问法时，从授权清单删除后重新导入全量文件，空历史文件会清空全部映射。

- 知识：`id` 唯一，`intent` 为意图名，二者用英文字母、数字、点、下划线或短横线，最长 64 字符。`title`、`section`、`version` 用于引用；`answer` 是可以直接展示的完整正文（含条件和例外）。`keywords` 填 1–30 个有区分度的短语，每个至少 2 个有效字符。只接收 `visibility:"public"`、`status:"published"`。`valid_from` 为生效日，`valid_to` 为不含当天的截止日或 `null`，日期按北京时间（UTC+8）解释，格式 `YYYY-MM-DD`。`channel` 取 `all`，或为同一意图分别提供 `web`、`mobile` 两条。每意图每渠道只允许一个当前版本，`all` 与细分渠道不能共存。撤下、更改或过期的知识不再通过网页展示旧答案与引用，但不是物理擦除。
- 历史：先离线整理为已授权、已解决、已人工审核的**用户问法**。`question` 为去除个人信息后的典型短语（规范化后 3–60 字），`intent` 必须存在于知识库，`authorized`、`resolved`、`approved` 必须均为布尔 `true`。可选 `agent_reply` 会被丢弃，建议直接删列。程序不接收原始多轮日志，也不验证授权真实性。只入库规范化问法的 SHA-256 摘要、长度和意图；不会展示历史原句、引用旧答复或将导入记录送给模型。摘要并非不可逆匿名化，短句可能被枚举，原始导入文件和备份也要单独保护。
- 匹配：中文规范化、关键词和相邻字对匹配，再加问法摘要匹配；只从当前生效的唯一公开条目回答。缺渠道最多追问两次，多意图、无依据、风险请求会建本地工单。非语义向量搜索，模糊问法、否定句和边界条件可能误判。请按业务调整 `engine.py` 的规则、关键词和测试。

## 4. 坐席在服务器上处理工单

工单确实写入本地 SQLite，但没有外部通知或在线排班，需安排人员定期查看。先执行第一条，使用实际单号替换示例：

```bash
docker compose exec ask python manage.py tickets
docker compose exec ask python manage.py show T-XXXXXXXXXXXX
docker compose exec ask python manage.py reply T-XXXXXXXXXXXX
docker compose exec ask python manage.py close T-XXXXXXXXXXXX
```

`reply` 等待从终端输入一行回复。非 Docker 去掉 `docker compose exec ask`。`QUEUED` 待处理 → 首次回复后 `HUMAN` → 结单 `CLOSED`；排队和处理期间机器人不回答业务问题。网页在当前工单可见时约每 4 秒获取新消息，关闭后只能新建对话。列表时间显示北京时间（UTC+8）。本地管理命令可查看关联对话，只授权可信管理员使用。

## 5. 可选 OpenAI 兼容模型

仅在数据出域、供应商留存及调用费用均已批准后启用。先在 `.env` 中配置以下变量，限制文件权限（例如 `chmod 600 .env`），重新执行 `docker compose up -d`。原生方式使用相同名称的环境变量并重启。

```dotenv
MODEL_BASE_URL=https://model.example.invalid/v1
MODEL_NAME=替换为实际模型名
MODEL_API_KEY=
```

上面是不可用占位地址，换成服务器或容器可达的受控端点；容器里的 `127.0.0.1` 是容器自身。不要把 `/chat/completions` 重复加到 URL。URL 和名称都非空才启用；需要认证时在服务器安全设置密钥。密钥不下发给浏览器，但 Docker 管理员可查看容器环境；不要分享含密钥的配置输出。

模型仅核验命中的公开条文能否回答当前问题。请求包含经基础遮盖的本轮输入、标题、章节和正文，不传其他会话、工单、历史样本或工具权限。模型返回 `YES` 才沿用已审核原文；`NO` 或非预期文本转人工。网络、协议或解析失败、超过约 6 秒时退回独立的本地规则和原文。模型输出永不直接展示。需要严格不出域时保持模型配置为空。

## 6. 数据、备份和安全边界

- Compose 命名卷 `ask-data` 挂到 `/data`，数据库为 `/data/ask.sqlite3`。`docker compose down` 默认保留卷，**不要加 `-v`**。更换项目目录或 Compose 项目名可能创建另一个卷。停机备份示例：先 `docker compose stop ask`，再 `docker compose cp ask:/data/ask.sqlite3 ./ask-backup.sqlite3`，最后 `docker compose start ask`。备份请移到受控加密存储，并演练恢复。非 Docker 停机后备份数据目录。
- 单租户匿名访客，依靠浏览器中 7 天有效的随机 HttpOnly、SameSite=Strict Cookie 隔离；不是账号认证。清 Cookie、换设备或过期后无法取回之前的对话，服务端记录不会自动删除。同一浏览器配置共享访问权。消息最多 500 字；重试用相同 `client_message_id` 防止重复落库。只有同一会话归属方能查看消息、来源和反馈。
- 当前聊天、工单、反馈保存在本机，SQLite 默认未加密。只做基础号码、邮箱及部分凭据遮盖，不能保证识别姓名、地址、自由文本中的隐私。禁止提交真实敏感数据。上线前补齐身份与权限、HTTPS 反向代理、可信 Host、限流与请求体上限、日志脱敏、静态加密、保留与删除策略、告警、审核和坐席值班。HTTPS 下设置 `COOKIE_SECURE=1`。没有自动清理、分布式并发保障或生产容量承诺。
- 本版是面向小型知识库的单机实现，未实现设计方案中的多租户、向量索引、外部工单系统或业务写入。接口和页面在 `app.py`、`static/`；检索与核验在 `engine.py`；数据库及导入校验在 `storage.py`；本机运维在 `manage.py`。

## 7. 复测

在干净目录解压，按第 2 节激活虚拟环境，执行：

```bash
python -m pip install -r requirements-test.txt
python -m pytest -q
python -m playwright install chromium
BROWSER_TEST=1 python -m pytest -q
```

已有 Chrome 时可跳过浏览器下载，最后一行改用 `BROWSER_TEST=1 CHROME_BIN=/实际路径/google-chrome python -m pytest -q`。未设置 `BROWSER_TEST=1` 时跳过浏览器用例。测试使用临时库、虚构数据、回环 HTTP 服务和本地模型模拟端点，覆盖会话归属、幂等、导入回滚、旧答案失效、并发交接、真实坐席命令、浏览器交互及移动视口。

本次已在 Python 3.12、Chrome 环境跑通 22 项测试。Compose 配置已通过 `docker compose config` 等价校验；验收机没有 Docker 守护进程，未实测镜像构建、容器启动、卷重启恢复和容器健康状态。未接真实模型、业务数据或外部工单服务，未进行公网安全验收和负载测试。
