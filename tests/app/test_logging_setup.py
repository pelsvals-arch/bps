import logging

from betdash.logging_setup import configure_logging


def _ours(root: logging.Logger) -> list[logging.Handler]:
    return [h for h in root.handlers if getattr(h, "_betdash_handler", False)]


def test_configure_logging_enables_info_on_stdout():
    root = logging.getLogger()
    original_level = root.level
    original_handlers = list(root.handlers)
    try:
        for handler in _ours(root):
            root.removeHandler(handler)
        root.level = logging.WARNING

        configure_logging()

        added = _ours(root)
        assert len(added) == 1
        assert isinstance(added[0], logging.StreamHandler)
        assert added[0].level == logging.INFO
        assert root.level == logging.INFO
        assert logging.getLogger("betdash.models.trainer").getEffectiveLevel() == logging.INFO
    finally:
        for handler in _ours(root):
            root.removeHandler(handler)
        root.setLevel(original_level)
        root.handlers[:] = original_handlers


def test_configure_logging_is_idempotent():
    root = logging.getLogger()
    original_level = root.level
    original_handlers = list(root.handlers)
    try:
        for handler in _ours(root):
            root.removeHandler(handler)

        configure_logging()
        configure_logging()

        assert len(_ours(root)) == 1
    finally:
        for handler in _ours(root):
            root.removeHandler(handler)
        root.setLevel(original_level)
        root.handlers[:] = original_handlers
