# 郑州公园小红书内容采集器

按 `郑州主城区公园_最终样本_v7_高德评分.xlsx` 中的公园名称搜索小红书，收集笔记链接、笔记信息与一/二级评论，合并成一份 CSV。

## 功能

1. 从 Excel 的 `名称` 列读取 97 个公园，通用名称自动拼接区县级搜索词消歧。
2. 搜索页自动滚动、监听搜索接口、从 DOM 兜底提取笔记链接，按笔记 ID 去重。
3. 支持指定公园起止位置和笔记起止位置，可从任意位置续跑。
4. 解析标题、正文、发布时间、点赞、收藏、评论数与笔记链接。
5. 监听评论接口采集一级评论；自动点击「展开回复 / 更多回复」采集二级评论。
6. 数字（`1.2万` / `3.4k`）、时间（`昨天 18:20` / `3天前` / 时间戳）统一归一化。
7. 检测安全验证页面，自动冷却暂停并降低访问频率。
8. 双通道采集：优先 everyinfra 数据接口，失败或空结果时回退 DrissionPage 浏览器模拟。

## 安装

```bash
python -m pip install -r requirements.txt
```

浏览器通道需要本机 Chrome / Edge；默认自动探测，也可用 `browser_path` 指定。

## 运行

```bash
# 试跑：1 个公园、2 篇笔记
python main.py --test

# 采集前 10 个公园，每个公园 20 篇笔记
python main.py --park-start 1 --park-limit 10 --note-limit 20

# 从第 30 个公园开始续跑，每园 50 篇
python main.py --park-start 30 --note-start 1 --note-limit 50

# 只搜一个关键词
python main.py --keyword 紫荆山公园 --note-limit 30

# 无界面运行
python main.py --headless

# 强制只用浏览器
python main.py --no-api
```

> **重要**：小红书网页版目前强制登录才能搜索（未登录时接口返回 `-101 无登录信息` 并跳转到登录页）。
> 使用浏览器通道前，必须在 `config.json` 中设置 `"login_required": true` 且保持 `headless: false`，
> 程序会打开登录页，扫码登录后在终端按回车继续。登录状态会保存在 `user_data_dir` 中，后续可复用：
>
> ```json
> { "login_required": true, "headless": false, "user_data_dir": "./xhs_profile" }
> ```
>
> 如果已配置 everyinfra 接口，则无需浏览器登录。

## everyinfra 配置

复制 `config.example.json` 为 `config.json`，填写：

```json
{
  "everyinfra_base_url": "https://你的服务地址",
  "everyinfra_token": "你的令牌",
  "everyinfra_search_path": "/api/xhs/search",
  "everyinfra_detail_path": "/api/xhs/note",
  "everyinfra_comment_path": "/api/xhs/comments"
}
```

接口约定：`POST`，JSON 请求体，鉴权头 `Authorization: Bearer <token>`。

- 搜索：`{"keyword": "...", "limit": 20, "cursor": ""}`
- 详情：`{"note_id": "..."}`
- 评论：`{"note_id": "...", "level": 1 | 2}`

返回体兼容常见的 `data.items` / `data.notes` / `data.list` / `data.comments` 等包裹形式，字段别名在 `utils.normalize_note` 和 `utils.normalize_comment` 中集中处理；如果实际接口字段不同，调整这两处即可。未配置接口时自动只用浏览器。

## 分批采集（推荐）

97 个公园建议分 17 批跑，每批 6 个，按「名称独特性 → 区县」排序，独特的先采、易混淆的后采。批次计划按 Excel 行号定位，不受表格增删行影响。

```bash
# 1. 生成批次计划（只做一次）
python main.py --plan --batch-size 6

# 2. 逐批采集，随时可中断；重跑同一批会跳过已完成的公园
python main.py --batch 1 --note-limit 15 --headless --no-api
python main.py --batch 2 --note-limit 15 --headless --no-api
# ...

# 3. 全部跑完后合并为总表，并按 (笔记ID, 评论ID) 去重
python main.py --merge
```

- 每批输出 `output/batch_01.csv` … `batch_17.csv`，合并结果 `output/郑州公园小红书笔记评论.csv`。
- 进度记录在 `output/progress.json`，按公园行号追踪；中断后重跑同一批不会重复采集。
- **不要用 `--note-start` 续跑**：小红书搜索排序每次都变，按位置续跑会采到不同笔记。去重交给 `--merge`。
- 建议每批之间间隔数小时，降低触发风控的概率。

## 输出

CSV 位于 `output/郑州公园小红书笔记评论.csv`，UTF-8 BOM 编码，可直接在 Excel 打开。每条评论一行，笔记信息重复填充；没有评论的笔记也保留一行。

字段：`序号 / 公园行号 / 公园编号 / 公园名称 / 区县 / 搜索关键词 / 笔记ID / 笔记标题 / 笔记正文 / 笔记发布时间 / 笔记点赞数 / 笔记收藏数 / 笔记评论数 / 笔记链接 / 笔记作者 / 作者ID / 评论层级 / 父评论ID / 评论ID / 评论人 / 评论人ID / 评论时间 / IP属地 / 评论内容 / 评论点赞数 / 采集时间 / 数据来源`。

## 反爬说明

- 随机延时间隔可通过 `delay_min` / `delay_max` 调整，建议不低于 1.5 秒。
- 命中安全验证后暂停 `cooldown_seconds` 秒并重试，超过 `max_retries` 则跳过当前项。
- 大批量采集建议配合持久化用户目录 `user_data_dir` 并保持登录状态。
