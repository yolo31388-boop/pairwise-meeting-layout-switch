# pairwise-meeting-layout-switch

## 领域

应用开发

## 主题

视频会议布局切换

## 说明

布局按共享优先、视图按内容比例、关闭按占位头像、入会按增量重排、横屏按安全区适配、切换按动画过渡。

## 六个修复点与函数映射

| # | 线上现象 | 修复点 | 核心函数 | 关键行为 |
|---|----------|--------|----------|----------|
| 1 | 共享屏幕时自己的摄像头被切成一条细缝 | 布局按共享优先 | `mtl_share_priority` | 共享内容占主舞台（`stage_ratio ≥ 0.6`），参会者收进侧栏；侧栏有最小宽度下限，格子保持 4:3，不会压成细缝；槽位满时分页而不是继续压缩 |
| 2 | 切到演讲者视图，共享内容没占满主区域 | 视图按内容比例 | `mtl_content_ratio` | 按容器与内容真实宽高做 contain/cover，居中留边可追溯，`stretched` 恒为 False；演讲者视图下主区域集成整块给共享内容 |
| 3 | 关闭摄像头后其他人看到黑屏 | 关闭按占位头像 | `mtl_placeholder_avatar` | 摄像头关闭的格子渲染首字母头像（配色由稳定 `user_id` 派生），`black_screen` 恒为 False；摄像头开启时也带 `fallback` 头像，弱网首帧不留黑 |
| 4 | 会议中有人入会，布局不自动重排 | 入会按增量重排 | `mtl_join_relayout` | 新成员只占新槽位，已存在成员矩形逐像素不变（`moved` 为空）；`left` 显式报告离会；溢出按页顺延 |
| 5 | 手机上横屏参会，画面被裁掉两侧 | 横屏按安全区适配 | `mtl_landscape_safe` | 旋转后交换宽高，刘海（左/右/双侧）、状态栏、底部指示条全部进入安全区，内容落在 `usable` 内，`clipped` 恒为 False |
| 6 | 切换视图生硬跳变 | 切换按动画过渡 | `mtl_transition` | 前后布局逐元素矩形插值，新格子缩放入场、离开格子淡出；`jump` 恒为 False；`reduced_motion` 只输出终态一帧 |

管线函数：`load_meetinglayout`（dict / JSON 字符串 / 文件路径载入）、
`build_meetinglayout`（舞台 + 侧栏/网格 + 头像 + 安全区的确定性布局树）、
`render_meetinglayout`（HTML 片段，含舞台视频、头像占位与转义）、
`validate_meetinglayout`（越界 / 重叠 / 细缝 / 黑屏 / 安全区裁切硬失败）、
`metrics_meetinglayout`、`audit_meetinglayout`（六项修复逐项证据）、
`fallback_meetinglayout`（单列画廊兜底，绝不黑屏）、
`determinism_meetinglayout`（同输入重复构建摘要一致）、
`replay_meetinglayout`（入会 / 离会 / 共享 / 视图 / 摄像头 / 旋转事件回放）。

所有入口都是纯函数，接受 `*args`，且同时支持 `fn(spec)`、`fn(width, height)`、
`fn(spec, participants)` 等调用方式；非法输入返回结构化中性结果而不抛异常，
输出可直接 JSON 序列化。

## 目录

- `web/__init__.py`
- `web/meetinglayout.py`：15 个函数，全部已实现
- `tests/test_meetinglayout.py`：15 个参数化冒烟用例
- `tests/test_meetinglayout_behavior.py`：六个修复点与管线函数的行为用例
- `conftest.py`：把仓库根目录加入 `sys.path`

## 运行

```bash
python -m pytest -q
```

当前状态：44 个用例全部通过（15 契约 + 29 行为）。
