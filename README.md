# pairwise-pdf-reader-nav

## 领域

应用开发

## 主题

PDF 阅读器目录与批注

## 说明

跳转按页索引、缩放按锚点、批注按文档。

## 目录

- `desktop/__init__.py`
- `desktop/pdfnav.py`：15 个待实现函数，当前全部抛出 `NotImplementedError`
- `tests/test_pdfnav.py`：15 个参数化用例
- `conftest.py`：把仓库根目录加入 `sys.path`

## 运行

```bash
python -m pytest -q
```

初始状态：15 个用例全部失败。
