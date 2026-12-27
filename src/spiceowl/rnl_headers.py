"""RNL language and bundled imports for newly generated sources only."""

VERSION = "0.4"
SPECTRE_HEADER = (
    f'// @RNL(type="header") {{ @VERSION("{VERSION}"); '
    f'@USE-PACKAGE(name="rnl-std-all", version="{VERSION}") }}'
)


def symbol_header(package: str) -> str:
    # The exported package has its own version, independent of the language.
    return (
        '@RNL(type="header") {\n'
        f'  @VERSION("{VERSION}");\n'
        f'  @PACKAGE(name="{package}", version="0.1");\n'
        f'  @USE-PACKAGE(name="rnl-std-basic", version="{VERSION}")\n'
        '}\n'
    )
