# dsh-plugin-mp-publisher

微信公众号（公众号）自动化插件，跑在 **DeepSeek Harness（DSH）** 里：在会话侧边栏开一个抽屉，填题材 → 出草稿 → 直接进公众号草稿箱。

插件本体只负责 UI 与任务调度，真正的写稿/排版/上传逻辑在 `scripts/` 下的 Python 脚本里。

## 能干什么

| 能力 | 入口 | 说明 |
|---|---|---|
| 写稿进草稿箱 | `scripts/publish.py` | 调 LLM 写正文 → 排版 → 建封面临时草稿 |
| 选题采集 | `scripts/collect.py` | 从 RSS 源采集候选题，按相关度/时效打分 |
| 选题生成 | `scripts/propose_topics.py` | 让模型直接提选题 |
| 全自动模式 | `scripts/auto_publish.py` | 采集 → 选题 → 写稿 → 提交，一条链跑完 |
| AI 味检测 | `scripts/ai_taste.py` | 硬规则闸门，不合格触发重写 |
| 封面生成 | `scripts/cover.py` | 生成封面图 |
| Markdown 转公众号 HTML | `scripts/md2wx.js` | 内联样式，直接贴进编辑器也不掉格式 |

## 安装

### 1. 依赖

```bash
# Python 依赖（主要是 Pillow，用于封面）
pip install -r requirements.txt

# 插件运行时的 Node 依赖
npm install
```

### 2. 填配置

```bash
cp .env.example .env
```

`.env` 里必填：

```ini
# 公众号后台 → 设置与开发 → 基本配置
WX_APPID=wx****************
WX_SECRET=********************************

# 任何 OpenAI 兼容端点都行
LLM_BASE_URL=https://api.deepseek.com/v1
LLM_API_KEY=sk-********
LLM_MODEL=deepseek-chat
```

> 微信 API 请走直连。如果你挂着系统代理，把 `WX_NO_PROXY=1` 留着——否则微信侧看到的是境外 IP，IP 白名单校验会失败。

### 3. 装进 DSH

插件通过 `cordis.patch.yml` 注册：

```yaml
- insert:
    - id: mp-publisher
      name: 'dsh-plugin-mp-publisher'
```

把本目录放到你的 DSH 插件目录下（或用 `link:` 指向本目录），然后重启 DSH。启动后会话侧边栏出现「公众号」入口。

### 4. 指定项目根目录（可选）

脚本默认从**插件所在目录**找 `config.json`、`scripts/`、`out/`。如果你的项目放在别处：

```bash
export MP_PUBLISHER_HOME=/path/to/your/mp-automation
```

Windows PowerShell：

```powershell
$env:MP_PUBLISHER_HOME = "D:\my-projects\mp-automation"
```

前端抽屉里的「复制命令」也走这个值，不会再吐出一个写死的本机路径。

## 配置项

`config.json` 是主配置（首次运行可由 `scripts/set_config.py` 生成）：

```bash
python scripts/set_config.py --set 字数=1500 --add 禁用词=震惊
```

常用的几组：

| 组 | 键 | 含义 |
|---|---|---|
| 选题范围 | `启用` / `方向` / `必须要有的词` / `不要的词` / `最低相关分` | 决定采集到的题能不能用 |
| 写作 | `字数` / `风格` / `温度` | 传给 LLM 的写作参数 |
| 排版 | `主题` | 公众号排版主题名 |

⚠️ `config.json`、`topics.json`、`.env` 都已在 `.gitignore` 里排除——它们装的是**你自己的**账号数据。

## 目录结构

```
.
├── index.js           插件服务端：HTTP 路由 + 任务调度
├── client.js          插件前端：侧边栏抽屉 UI
├── cordis.patch.yml   DSH 注册片段
├── icon.svg
├── locale/            中英文界面文案
├── docs/              设计说明与使用手册
├── scripts/           真正的业务逻辑（Python + 一个 Node 排版脚本）
├── .env.example       配置模板
└── requirements.txt
```

## 工作流

```
collect.py / propose_topics.py  →  topics.json（选题池）
            ↓
        publish.py  →  LLM 写稿 → ai_taste.py 质检 → md2wx.js 排版
            ↓
        cover.py 生成封面
            ↓
        wx_draft.py  →  公众号草稿箱
```

`auto_publish.py` 把上面这条链串成一次执行。

## 需要的公众号权限

- 认证过的服务号或订阅号
- 后台「IP 白名单」里加上你的出口 IP
- 接口权限：新建草稿、上传图文素材、上传永久素材

## 说明

- 本插件由个人项目整理而来，接口以 2026-11 的公众号后台为准。
- `scripts/` 里的 `collect.py`、`propose_topics.py` 依赖外部 RSS 源与 LLM 端点，跑不通先看 `out/*.log`。
- 不包含任何账号凭据、密钥或个人数据。

## License

MIT
