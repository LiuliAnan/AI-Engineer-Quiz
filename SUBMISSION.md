# 素材检索与 CSV 导出

[GitHub Fork](https://github.com/LiuliAnan/AI-Engineer-Quiz) · [作业分支 `codex/asset-search-export`](https://github.com/LiuliAnan/AI-Engineer-Quiz/tree/codex/asset-search-export) · [查看全部改动](https://github.com/LiuliAnan/AI-Engineer-Quiz/compare/3aa137ccde6f981981582f6f71b81448c72a9dab...codex/asset-search-export)

## 本地运行

基于 `3aa137ccde6f981981582f6f71b81448c72a9dab`，保留上游和分步提交历史。以下命令在 Windows PowerShell、Python 3.12 和 uv 环境下执行，SQLite 需支持 FTS5。已有工作目录时可跳过克隆步骤。

```powershell
git clone -b codex/asset-search-export https://github.com/LiuliAnan/AI-Engineer-Quiz.git quiz
Set-Location quiz
uv venv --python 3.12
uv pip install -e '.[dev]'
$env:KEEPSTACK_AI_ENABLED = 'false'
$env:KEEPSTACK_OCR_ENABLED = 'false'
$env:KEEPSTACK_HOST = '127.0.0.1'
uv run --no-sync python -m pytest -q -rs
uv run --no-sync python -m keepstack seed
uv run --no-sync python -m keepstack
```

macOS / Linux 下将三行环境变量改为 `export KEEPSTACK_AI_ENABLED=false KEEPSTACK_OCR_ENABLED=false KEEPSTACK_HOST=127.0.0.1`。在空数据目录执行一次 seed 即可，重复运行会重复创建集合。打开 <http://127.0.0.1:8000>，用演示账号 `admin` / `admin` 登录。

## 验收路径与实测结果

1. 新库有 24 个素材、3 个集合，每页 12 条。从第 2 页点 **Export all to CSV**，得到 24 条数据。改为 **Oldest first** 回到第 1 页。
2. 搜索 `harbor`，选择 **Environment & Survey** 和 **image**。在 **Include all tags** 依次输入 `approved`、`campaign`，每个按 Enter 或点加号。此时有 2 条。在 **Exclude any tag** 添加 `internal` 后，列表与 CSV 均只剩 **Harbor survey photo**。点击条件可移除，**Clear all** 清除筛选并保留排序。
3. 打开素材，修改标题和描述并保存，增删标签后重新搜索、下载。Chrome 实测中文、逗号、引号、多行描述和含斜杠的标签均可回读。已模拟旧响应延迟和 HTTP 503，验证最新结果、失败重试及下载失败提示。零匹配下载仅含表头。

Windows、Python 3.12.7、SQLite 3.45.3 下 **37 项通过，2 项跳过**。跳过的是未安装的本地视觉模型和 Tesseract。已有启动事件和测试客户端产生 3 条弃用警告。`tests/test_library.py` 在隔离数据库生成测试数据，含 205 条匹配素材、重复时间戳和干扰项，按两个方向逐项比较分页 UUID 与完整导出，并覆盖鉴权、非法参数、标签冲突及编辑后索引。

## 接口与取舍

- `GET /api/assets` 和 `GET /api/assets/export.csv` 沿用 Bearer 登录鉴权。共用 `q`、`collection_id`、`media_type`、`sort`，重复传 `tag` 表示全部包含，重复传 `exclude_tag` 表示任一命中即排除。只查 active。标签去首尾空白、转小写、去重后按完整名称匹配。侧栏数字是全库统计。
- 保留 FTS5 字段和前缀分词。关键词最多 1024 字符，空白不限，纯标点返回空集。按 `created_at` 和唯一 `id` 同向排序。列表的 `limit` 范围为 1–200，`offset` 非负，非法值返回 422。导出忽略分页。编辑和 FTS 更新在同一事务内完成。
- CSV 为带 BOM 的 UTF-8，`tags` 是按名称排序的 JSON 字符串数组，无标签时为 `[]`。用标准库写 CSV，保留字段原值。导入表格软件处理不可信内容时请按文本读取。
- 无新增运行依赖。页面只展示关键词搜索，保留原语义接口。服务端分块输出，浏览器收到完整 Blob 后下载，超大导出受客户端内存限制。深分页使用 OFFSET，数据变动时不保证跨请求快照。
