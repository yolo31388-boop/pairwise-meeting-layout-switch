# pairwise-meeting-layout-switch

## 领域

应用开发

## 主题

视频会议布局切换

## 说明

布局按共享优先、关闭按占位、入会按重排。

## 目录

- `web/__init__.py`
- `web/meetinglayout.py`：15 个待实现函数，当前全部抛出 `NotImplementedError`
- `tests/test_meetinglayout.py`：15 个参数化用例
- `conftest.py`：把仓库根目录加入 `sys.path`

## 运行

```bash
python -m pytest -q
```

初始状态：15 个用例全部失败。
