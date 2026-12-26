#!/usr/bin/env python3
"""TeX formulas as MathML, which browsers draw themselves: the part of TeX that papers use most. For the pages of
bin/boardreport.py, which reach no outside file. What is not known here is said, not guessed. Standard library only."""
import html
import re

GREEK = dict(zip(
    "alpha beta gamma delta epsilon varepsilon zeta eta theta vartheta iota kappa lambda mu nu xi omicron pi varpi rho varrho sigma varsigma tau "
    "upsilon phi varphi chi psi omega Gamma Delta Theta Lambda Xi Pi Sigma Upsilon Phi Psi Omega".split(),
    "α β γ δ ϵ ε ζ η θ ϑ ι κ λ μ ν ξ ο π ϖ ρ ϱ σ ς τ υ ϕ φ χ ψ ω Γ Δ Θ Λ Ξ Π Σ Υ Φ Ψ Ω".split()))
PLAIN = {"partial": "∂", "nabla": "∇", "infty": "∞", "hbar": "ℏ", "ell": "ℓ", "Re": "ℜ", "Im": "ℑ", "emptyset": "∅", "angle": "∠", "AA": "Å",
         "degree": "°", "prime": "′", "ldots": "…", "dots": "…", "dagger": "†", "aleph": "ℵ", "micro": "µ"}
SIGNS = {"cdot": "⋅", "times": "×", "div": "÷", "pm": "±", "mp": "∓", "ast": "∗", "star": "⋆", "circ": "∘", "bullet": "∙", "otimes": "⊗", "oplus": "⊕",
         "leq": "≤", "le": "≤", "geq": "≥", "ge": "≥", "neq": "≠", "ne": "≠", "ll": "≪", "gg": "≫", "approx": "≈", "sim": "∼", "simeq": "≃", "cong": "≅",
         "equiv": "≡", "propto": "∝", "to": "→", "rightarrow": "→", "leftarrow": "←", "Rightarrow": "⇒", "Leftrightarrow": "⇔", "leftrightarrow": "↔",
         "mapsto": "↦", "uparrow": "↑", "downarrow": "↓", "in": "∈", "notin": "∉", "subset": "⊂", "subseteq": "⊆", "cup": "∪", "cap": "∩", "forall": "∀",
         "exists": "∃", "neg": "¬", "land": "∧", "lor": "∨", "parallel": "∥", "perp": "⊥", "mid": "∣", "cdots": "⋯", "vdots": "⋮", "ddots": "⋱",
         "langle": "⟨", "rangle": "⟩", "lfloor": "⌊", "rfloor": "⌋", "lceil": "⌈", "rceil": "⌉", "lvert": "|", "rvert": "|", "vert": "|",
         "lVert": "‖", "rVert": "‖", "Vert": "‖", "colon": ":", "lbrace": "{", "rbrace": "}", "setminus": "∖", "wedge": "∧", "vee": "∨"}
LARGE = {"sum": "∑", "prod": "∏", "int": "∫", "iint": "∬", "iiint": "∭", "oint": "∮", "bigcup": "⋃", "bigcap": "⋂"}
NAMES = set("sin cos tan cot sec csc arcsin arccos arctan sinh cosh tanh exp log ln det dim ker arg deg gcd Pr sgn erf erfc tr".split())
UNDER = {"lim", "max", "min", "sup", "inf", "limsup", "liminf", "argmax", "argmin"}
FENCES = set("()[]|{}⟨⟩⌊⌋⌈⌉‖/")  # as large as they are written, unless \left and \right ask for more
MARKS = {"hat": "\u0302", "bar": "\u0304", "tilde": "\u0303", "vec": "\u20d7", "dot": "\u0307", "ddot": "\u0308", "check": "\u030c"}  # on one letter
OVER = {"hat": "^", "widehat": "^", "bar": "¯", "overline": "¯", "tilde": "~", "widetilde": "~", "vec": "→", "dot": "˙", "ddot": "¨", "check": "ˇ"}
SPACES = {",": ".167em", ":": ".222em", ";": ".278em", "!": "-.167em", " ": ".25em", "quad": "1em", "qquad": "2em", "enspace": ".5em", "thinspace": ".167em"}
SIZES = {"big", "Big", "bigg", "Bigg", "bigl", "bigr", "Bigl", "Bigr", "biggl", "biggr", "Biggl", "Biggr", "bigm", "Bigm"}
NOTHING = {"displaystyle", "textstyle", "scriptstyle", "limits", "nolimits", "nonumber", "notag"}
GRIDS = {"aligned": ("", ""), "align": ("", ""), "align*": ("", ""), "gathered": ("", ""), "split": ("", ""), "cases": ("{", ""), "matrix": ("", ""),
         "pmatrix": ("(", ")"), "bmatrix": ("[", "]"), "vmatrix": ("|", "|"), "array": ("", "")}
TOKEN = re.compile(r"\\[A-Za-z]+\*?|\\.|\d+(?:[.,]\d+)*|\s+|.", re.S)
HOLES = {"B": "ℬ", "E": "ℰ", "F": "ℱ", "H": "ℋ", "I": "ℐ", "L": "ℒ", "M": "ℳ", "R": "ℛ", "e": "ℯ", "g": "ℊ", "o": "ℴ"}  # script letters older than their block
DOUBLE = {"C": "ℂ", "H": "ℍ", "N": "ℕ", "P": "ℙ", "Q": "ℚ", "R": "ℝ", "Z": "ℤ"}


class Unknown(ValueError):
    """The formula holds something that is not known here."""


def lettered(text, style):
    """Letters in the style TeX asks for, as the characters Unicode has for them (browsers no longer take mathvariant)."""
    out = ""
    for sign in text:
        place = ord(sign.lower()) - 97 if sign.isascii() and sign.isalpha() else None
        if style == "bold" and place is not None:
            out += chr((0x1D400 if sign.isupper() else 0x1D41A) + place)
        elif style == "bold" and sign.isdigit() and sign.isascii():
            out += chr(0x1D7CE + int(sign))
        elif style == "bold" and "α" <= sign <= "ω":
            out += chr(0x1D6C2 + ord(sign) - ord("α"))
        elif style == "bold" and "Α" <= sign <= "Ω":
            out += chr(0x1D6A8 + ord(sign) - ord("Α"))
        elif style == "script" and place is not None:
            out += HOLES.get(sign) or chr((0x1D49C if sign.isupper() else 0x1D4B6) + place)
        elif style == "double" and place is not None:
            out += DOUBLE.get(sign) or chr((0x1D538 if sign.isupper() else 0x1D552) + place)
        else:
            out += sign
    return out


def slanted(sign):
    """One letter slanted as formulas have it, as a character of its own (it can then carry a mark)."""
    if sign.isascii() and sign.isalpha():
        return "ℎ" if sign == "h" else chr((0x1D434 if sign.isupper() else 0x1D44E) + ord(sign.lower()) - 97)
    return chr(0x1D6FC + ord(sign) - ord("α")) if "α" <= sign <= "ω" else sign


STYLES = {"mathbf": "bold", "boldsymbol": "bold", "bm": "bold", "mathcal": "script", "mathscr": "script", "mathbb": "double"}


class Reader:
    def __init__(self, text):
        self.tokens = [token for token in TOKEN.findall(text) if not token.isspace() or False]
        self.source, self.at = text, 0
        # inside \text{…} and the like the spaces count: read there from the source
        self.places, place = [], 0
        for found in TOKEN.finditer(text):
            if not found.group(0).isspace():
                self.places.append(found.start())

    def peek(self):
        return self.tokens[self.at] if self.at < len(self.tokens) else None

    def take(self):
        token = self.peek()
        self.at += 1
        return token

    def words(self):
        """What stands in {…} as it is written, spaces and all."""
        if self.peek() != "{":
            return self.take() or ""
        start, depth = self.places[self.at] + 1, 0
        while self.peek() is not None:
            token = self.take()
            depth += {"{": 1, "}": -1}.get(token, 0)
            if depth == 0:
                return self.source[start:self.places[self.at - 1]]
        raise Unknown("a { is not closed")

    def group(self, style=None):
        """The next {…}, or the single thing that stands there."""
        if self.peek() is None:
            raise Unknown("the formula ends where a part of it is still to come")
        if self.peek() == "{":
            self.take()
            inner = self.row({"}"}, style)
            if self.take() != "}":
                raise Unknown("a { is not closed")
            return inner
        return self.atom(style)

    def row(self, ends, style=None):
        """Everything up to one of ``ends`` (left where it is), as one element."""
        parts = []
        while self.peek() is not None and self.peek() not in ends:
            parts.append(self.scripted(style))
        parts = [part for part in parts if part]
        return parts[0] if len(parts) == 1 else "<mrow>%s</mrow>" % "".join(parts)

    def scripted(self, style=None):
        """One thing, with what stands below and above it."""
        first = self.peek()
        base = "<mrow></mrow>" if first in ("^", "_") else self.atom(style)
        below = above = None
        marks = ""
        while self.peek() in ("^", "_", "'", "\\limits", "\\nolimits"):
            token = self.take()
            if (above if token == "^" else below if token == "_" else None) is not None:
                raise Unknown("two %s after one thing: put what belongs together into { }" % token)
            if token == "'":
                marks += "′"
            elif token == "^":
                above = self.group(style)
            elif token == "_":
                below = self.group(style)
        if marks:
            prime = '<mo lspace="0" rspace="0">%s</mo>' % {"′′": "″", "′′′": "‴"}.get(marks, marks)
            above = "<mrow>%s%s</mrow>" % (prime, above) if above else prime
        name = first[1:] if first and first.startswith("\\") else ""
        after = "" if name not in NAMES and name not in UNDER else '<mo>\u2061</mo>' + (
            "" if self.peek() in (None, "(", "[", "{", "}", "\\left", "\\!", "\\,", "&", "\\\\") else '<mspace width=".167em"/>')
        if below is None and above is None:
            return base + after
        stacked = name in UNDER or name in ("sum", "prod", "bigcup", "bigcap")
        if below is not None and above is not None:
            tag, inner = "munderover" if stacked else "msubsup", base + below + above
        elif below is not None:
            tag, inner = "munder" if stacked else "msub", base + below
        else:
            tag, inner = "mover" if stacked else "msup", base + above
        return "<%s>%s</%s>%s" % (tag, inner, tag, after)

    def fence(self):
        token = self.take()
        if token is None:
            raise Unknown("\\left or \\right names no bracket")
        sign = "" if token == "." else SIGNS.get(token[1:], token[1:]) if token.startswith("\\") else token
        return '<mo stretchy="true">%s</mo>' % html.escape("‖" if token == "\\|" else sign) if sign else ""

    def grid(self, name):
        left, right = GRIDS[name]
        if name == "array":
            self.words()  # how its columns stand
        rows, cells = [], []
        while True:
            cells.append(self.row({"&", "\\\\", "\\end"}))
            token = self.take()
            if token == "&":
                continue
            rows.append(cells)
            cells = []
            if token is None:
                raise Unknown("\\begin{%s} is not closed" % name)
            if token == "\\end":
                if self.words() != name:
                    raise Unknown("\\begin{%s} is closed by another \\end" % name)
                break
        rows = [row for row in rows if any(cell != "<mrow></mrow>" for cell in row)]
        sides = name in ("aligned", "align", "align*", "split")
        drawn = "".join("<mtr>%s</mtr>" % "".join('<mtd%s>%s</mtd>' % (
            ' class="%s"' % ("l" if index % 2 else "r") if sides else ' class="l"' if name == "cases" else "", cell) for index, cell in enumerate(row)) for row in rows)
        table = '<mtable%s>%s</mtable>' % (' displaystyle="true"' if sides or name == "gathered" else "", drawn)
        mark = lambda sign: '<mo stretchy="true">%s</mo>' % sign if sign else ""
        return "<mrow>%s%s%s</mrow>" % (mark(left), table, mark(right)) if left or right else table

    def atom(self, style=None):
        token = self.take()
        if token == "{":
            self.at -= 1
            return self.group(style)
        if token in ("}", "&"):
            raise Unknown("a %s stands where nothing is open" % token)
        if token[0].isdigit():
            return "<mn>%s</mn>" % lettered(token, style)
        if token == "~":
            return '<mspace width=".25em"/>'
        if token == "'":
            return "<mo>′</mo>"
        if not token.startswith("\\"):
            if token.isalpha():
                shown = lettered(token, style)
                return "<mi>%s</mi>" % html.escape(shown)
            return "<mo%s>%s</mo>" % (' stretchy="false"' if token in FENCES else "", html.escape({"-": "−", "*": "∗"}.get(token, token)))
        name = token[1:]
        if name in GREEK:
            sign = lettered(GREEK[name], style)
            return '<mi mathvariant="normal">%s</mi>' % sign if name[0].isupper() and not style else "<mi>%s</mi>" % sign
        if name in PLAIN:
            return '<mi mathvariant="normal">%s</mi>' % PLAIN[name]
        if name in SIGNS:
            return "<mo%s>%s</mo>" % (' stretchy="false"' if SIGNS[name] in FENCES else "", html.escape(SIGNS[name]))
        if name in LARGE:
            return '<mo largeop="true"%s>%s</mo>' % ("" if "int" in name else ' movablelimits="true"', LARGE[name])
        if name in NAMES or name in UNDER:
            shown = {"argmax": "arg max", "argmin": "arg min", "limsup": "lim sup", "liminf": "lim inf"}.get(name, name)
            return ('<mo movablelimits="true" form="prefix" lspace="0" rspace="0">%s</mo>' if name in UNDER else "<mi>%s</mi>") % shown
        if name in SPACES:
            return '<mspace width="%s"/>' % SPACES[name]
        if name in ("frac", "dfrac", "tfrac"):
            return "<mfrac>%s%s</mfrac>" % (self.group(style), self.group(style))
        if name == "sqrt":
            if self.peek() == "[":
                self.take()
                order = self.row({"]"})
                self.take()
                return "<mroot>%s%s</mroot>" % (self.group(style), order)
            return "<msqrt>%s</msqrt>" % self.group(style)
        if name in OVER:
            one = self.tokens[self.at + 1] if self.tokens[self.at:self.at + 1] == ["{"] and self.tokens[self.at + 2:self.at + 3] == ["}"] else self.peek()
            one = GREEK.get(one[1:], "") if one and one.startswith("\\") else one or ""
            if name in MARKS and len(one) == 1 and one.isalpha():
                self.group()
                return "<mi>%s%s</mi>" % (lettered(one, style) if style else slanted(one), MARKS[name])
            stretch = name in ("overline", "widehat", "widetilde")
            return '<mover accent="true">%s<mo stretchy="%s">%s</mo></mover>' % (self.group(style), "true" if stretch else "false", OVER[name])
        if name == "underline":
            return "<munder>%s<mo stretchy=\"true\">_</mo></munder>" % self.group(style)
        if name in STYLES:
            return self.group(STYLES[name])
        if name in ("mathrm", "operatorname", "mathsf", "mathit"):
            words = self.words().strip()
            return '<mi mathvariant="normal">%s</mi>' % html.escape(words) if re.fullmatch(r"[A-Za-z]+", words) else Reader(words).whole() if words else ""
        if name in ("text", "textrm", "mbox", "textbf", "textit"):
            return "<mtext>%s</mtext>" % html.escape(self.words()).replace(" ", "&#160;")
        if name == "left":
            open_ = self.fence()
            inner = ""
            while self.peek() is not None and self.peek() != "\\right":
                inner += self.scripted(style)
            if self.take() != "\\right":
                raise Unknown("\\left has no \\right")
            return "<mrow>%s%s%s</mrow>" % (open_, inner, self.fence())
        if name in SIZES:
            return self.fence()
        if name == "begin":
            kind = self.words()
            if kind not in GRIDS:
                raise Unknown("\\begin{%s} is not known here (%s)" % (kind, ", ".join(GRIDS)))
            return self.grid(kind)
        if name in NOTHING:
            return ""
        if name in ("label", "tag"):
            self.words()
            return ""
        if name == "not" and self.peek() == "=":
            self.take()
            return "<mo>≠</mo>"
        if name in ("|", "{", "}"):
            return '<mo stretchy="false">%s</mo>' % ("‖" if name == "|" else name)
        if name in ("%", "#", "_", "&", "$"):
            return "<mo>%s</mo>" % html.escape(name)
        raise Unknown("%s is not known here: write it another way" % token)

    def whole(self):
        inner = self.row(set())
        if self.peek() is not None:
            raise Unknown("%s stands where nothing is open" % self.peek())
        return inner


def mathml(tex, block=False):
    """A formula as MathML. ``block``: on a line of its own, where \\\\ begins another one."""
    text = tex.strip()
    if not text:
        raise Unknown("the formula is empty")
    if block and re.search(r"\\\\", re.sub(r"\\begin\{(\w+\*?)\}.*?\\end\{\1\}", "", text, flags=re.S)):
        text = "\\begin{%s}%s\\end{%s}" % (("aligned" if "&" in text else "gathered",) + (text,) + ("aligned" if "&" in text else "gathered",))
    try:
        return '<math%s>%s</math>' % (' display="block"' if block else "", Reader(text).whole())
    except RecursionError:
        raise Unknown("its brackets go too deep") from None
