from betdash_next import __version__


def test_package_has_explicit_experimental_version() -> None:
    assert __version__ == "0.1.0"
