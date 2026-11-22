import os

def get_project_root() -> str:
    """返回 src 目录；保留历史函数名作为项目内资源的路径基准。"""
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

def get_abs_path(relative_path: str) -> str:
    """将相对于 src 的资源路径转换为绝对路径，如 config/rag.yml。"""
    return os.path.join(get_project_root(), relative_path)
