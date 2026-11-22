import pytest

from utils.logger import get_logger


@pytest.fixture
def scenario_caplog(caplog):
    """应用日志不传播到 root，测试显式挂载捕获 handler。"""
    logger = get_logger()
    logger.addHandler(caplog.handler)
    try:
        yield caplog
    finally:
        logger.removeHandler(caplog.handler)
