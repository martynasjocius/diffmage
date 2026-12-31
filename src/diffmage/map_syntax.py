"""Functions and classes in code of every language the Map splits but Python, with tree-sitter.

One walker for all of them, told by a table what each grammar calls a function, a class, and the
things that only hold them (a namespace, an `impl`, a class's body). The rule is Python's: a
function not inside another function, so top-level functions and the methods of classes; a
closure or callback stays part of the function it is in. In JavaScript and TypeScript a function
assigned to a name (`const add = (a, b) => ...`) is one too, as that is how much of it is written.

The walker goes only into what the table names as holding functions, never into expressions, so
a missed kind of holder makes the Map coarser, never wrong. A tree with any error is not used at
all: a file that does not parse is one unit, as Python's is.
"""

from __future__ import annotations

import functools
import importlib
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from tree_sitter import Node, Parser

Span = tuple[int, int, str]  # First line, last line, name

C_COMMENTS = ("//", "/*", "*")  # A block comment's lines start with * by custom
HASH_COMMENTS = ("#",)
PREPROCESSOR = frozenset({"preproc_if", "preproc_ifdef", "preproc_else", "preproc_elif"})


@dataclass(frozen=True, slots=True)
class Grammar:
    module: str  # The grammar's package
    functions: frozenset[str]  # Named functions and methods
    classes: frozenset[str] = frozenset()  # What holds methods, and names them: "Cart.total"
    holders: frozenset[str] = frozenset()  # What only holds them: namespaces, class bodies
    anonymous: frozenset[str] = frozenset()  # Closures: a function only when given a name
    named_by: frozenset[str] = frozenset()  # What gives one a name: `const f = () => ...`
    decorators: frozenset[str] = frozenset()  # Lines above a function that are part of it
    comments: tuple[str, ...] = C_COMMENTS
    language: str = "language"  # The grammar's function that makes the language


JAVASCRIPT = Grammar(
    "tree_sitter_javascript",
    functions=frozenset({"function_declaration", "generator_function_declaration"})
    | {"method_definition"},
    classes=frozenset({"class_declaration", "abstract_class_declaration", "class"}),
    holders=frozenset({"export_statement", "class_body"}),
    anonymous=frozenset({"function_expression", "function", "generator_function"})
    | {"arrow_function"},
    named_by=frozenset({"lexical_declaration", "variable_declaration", "export_statement"})
    | {"public_field_definition", "field_definition"},
    decorators=frozenset({"decorator"}),
)


def _like(grammar: Grammar, module: str, language: str) -> Grammar:
    return Grammar(
        module,
        grammar.functions,
        grammar.classes,
        grammar.holders,
        grammar.anonymous,
        grammar.named_by,
        grammar.decorators,
        grammar.comments,
        language,
    )


GRAMMARS = {
    **dict.fromkeys((".js", ".jsx", ".mjs", ".cjs"), JAVASCRIPT),  # JSX is in the grammar
    **dict.fromkeys(
        (".ts", ".mts", ".cts"), _like(JAVASCRIPT, "tree_sitter_typescript", "language_typescript")
    ),
    ".tsx": _like(JAVASCRIPT, "tree_sitter_typescript", "language_tsx"),
    ".go": Grammar(
        "tree_sitter_go",
        functions=frozenset({"function_declaration", "method_declaration"}),
        anonymous=frozenset({"func_literal"}),
    ),
    ".rs": Grammar(
        "tree_sitter_rust",
        functions=frozenset({"function_item"}),
        classes=frozenset({"impl_item", "trait_item"}),
        holders=frozenset({"declaration_list", "mod_item"}),
        anonymous=frozenset({"closure_expression"}),
        decorators=frozenset({"attribute_item"}),  # #[test], above the fn
    ),
    **dict.fromkeys(
        (".c", ".h"),
        Grammar(
            "tree_sitter_c",
            functions=frozenset({"function_definition"}),
            holders=PREPROCESSOR | {"linkage_specification", "declaration_list"},
        ),
    ),
    **dict.fromkeys(
        (".cc", ".cpp", ".cxx", ".hpp", ".hh"),
        Grammar(
            "tree_sitter_cpp",
            functions=frozenset({"function_definition"}),
            classes=frozenset({"class_specifier", "struct_specifier"}),
            holders=PREPROCESSOR
            | {"namespace_definition", "declaration_list", "linkage_specification"}
            | {"template_declaration", "field_declaration_list"},
            anonymous=frozenset({"lambda_expression"}),
            # A template's own lines, above what it holds: part of that function or class
            decorators=frozenset({"template_parameter_list", "requires_clause"}),
        ),
    ),
    ".java": Grammar(
        "tree_sitter_java",
        functions=frozenset({"method_declaration", "constructor_declaration"}),
        classes=frozenset({"class_declaration", "interface_declaration", "enum_declaration"})
        | {"record_declaration"},
        holders=frozenset({"class_body", "interface_body", "enum_body", "enum_body_declarations"}),
        anonymous=frozenset({"lambda_expression"}),
    ),
    ".cs": Grammar(
        "tree_sitter_c_sharp",
        functions=frozenset({"method_declaration", "constructor_declaration"})
        | {"destructor_declaration", "operator_declaration", "local_function_statement"},
        classes=frozenset({"class_declaration", "struct_declaration", "interface_declaration"})
        | {"record_declaration"},
        holders=frozenset({"namespace_declaration", "file_scoped_namespace_declaration"})
        | {"declaration_list"},
        anonymous=frozenset({"lambda_expression", "anonymous_method_expression"}),
    ),
    ".rb": Grammar(
        "tree_sitter_ruby",
        functions=frozenset({"method", "singleton_method"}),
        classes=frozenset({"class", "module", "singleton_class"}),
        holders=frozenset({"body_statement"}),
        anonymous=frozenset({"lambda", "block", "do_block"}),
        comments=HASH_COMMENTS,
    ),
    ".php": Grammar(
        "tree_sitter_php",
        functions=frozenset({"function_definition", "method_declaration"}),
        classes=frozenset({"class_declaration", "interface_declaration", "trait_declaration"})
        | {"enum_declaration"},
        holders=frozenset({"namespace_definition", "compound_statement", "declaration_list"})
        | {"enum_declaration_list"},
        anonymous=frozenset({"anonymous_function", "arrow_function"}),
        comments=(*C_COMMENTS, "#"),
        language="language_php",  # With the HTML around <?php
    ),
}


@functools.cache
def _parser(grammar: Grammar) -> Parser:
    """Imported when first needed: most runs read few languages, and a hook never does."""
    from tree_sitter import Language, Parser

    module = importlib.import_module(grammar.module)
    language: object = getattr(module, grammar.language)()  # A capsule, not the deprecated int
    return Parser(Language(language))


def find(source: str, suffix: str) -> tuple[list[Span], list[Span]] | None:
    """Functions and methods, and the classes holding them, in line order; None when the file
    does not parse or holds no function."""
    if "\0" in source:  # Not source code: a compiled file named like it (Guile's .go), and slow
        return None
    grammar = GRAMMARS[suffix]
    try:
        parser = _parser(grammar)
    except ImportError:  # An install made before its grammar was added: whole, as unsupported
        return None
    root = parser.parse(source.encode("utf-8", "surrogatepass")).root_node
    if root.has_error:
        return None
    functions: list[Span] = []
    classes: list[Span] = []
    _walk(root, grammar, "", functions, classes)
    return (functions, classes) if functions else None


def _walk(
    node: Node, grammar: Grammar, holder: str, functions: list[Span], classes: list[Span]
) -> None:
    decorated: int | None = None  # The first line of decorators just above what comes next
    for child in node.named_children:
        if child.type in grammar.decorators:
            decorated = decorated or _rows(child)[0]
            continue
        first, last = _rows(child)
        first = decorated or first
        decorated = None
        if child.type in grammar.functions:
            receiver = _receiver(child)  # Go: func (p *Point) Dist() is Point.Dist
            functions.append((first, last, _qualified(receiver or holder, _name(child))))
        elif child.type in grammar.classes:
            name = _name(child)
            classes.append((first, last, _qualified(holder, name)))
            _walk(child, grammar, _qualified(holder, name), functions, classes)
        elif child.type in grammar.named_by and (found := _assigned(child, grammar, holder)):
            functions.extend(found)
        elif child.type in grammar.holders:
            _walk(child, grammar, holder, functions, classes)


def _assigned(node: Node, grammar: Grammar, holder: str) -> list[Span]:
    """Closures given a name: by the node itself (a class field, `export default`) or by its
    declarators (`const a = () => 1, b = () => 2`). One alone takes the statement's lines."""
    candidates = [node, *(c for c in node.named_children if c.type == "variable_declarator")]
    named = [
        c
        for c in candidates
        if (value := c.child_by_field_name("value")) is not None and value.type in grammar.anonymous
    ]
    first, last = _rows(node)
    return [
        (*((first, last) if len(named) == 1 else _rows(c)), _qualified(holder, _name(c)))
        for c in named
    ]


def _name(node: Node) -> str:
    """What the code calls it: its name, a C function's declarator, or a Rust `impl`'s type.
    The declarator before the type, which in C is what the function returns."""
    for field in ("name", "property"):
        if (named := node.child_by_field_name(field)) is not None:
            return _text(named)
    declarator = node.child_by_field_name("declarator")
    while declarator is not None:  # int *make(void): through the pointer to the function
        inner = declarator.child_by_field_name("declarator")
        if declarator.type == "function_declarator" and inner is not None:
            return _text(inner)
        declarator = inner
    if (named := node.child_by_field_name("type")) is not None:  # impl Display for Point
        return _text(named)
    return "default"  # export default function () {}


def _receiver(node: Node) -> str:
    receiver = node.child_by_field_name("receiver")
    if receiver is None:
        return ""
    types = [n for n in _descendants(receiver) if n.type == "type_identifier"]
    return _text(types[-1]) if types else ""


def _descendants(node: Node) -> list[Node]:
    found: list[Node] = []
    for child in node.named_children:
        found.extend([child, *_descendants(child)])
    return found


def _qualified(holder: str, name: str) -> str:
    return f"{holder}.{name}" if holder else name


def _rows(node: Node) -> tuple[int, int]:
    return node.start_point.row + 1, node.end_point.row + 1


def _text(node: Node) -> str:
    text = node.text
    return " ".join(text.decode("utf-8", "replace").split()) if text else ""
