import logging

import pytest


@pytest.fixture(autouse=True)
def reset_fde_logger():
    """CLI tests configure logging; undo it so a closed stream is never written to later."""
    yield
    logger = logging.getLogger("fde_kit")
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
    logger.propagate = True
    logger.setLevel(logging.NOTSET)
