"""v262 - the last line of defence against the em dash (v424: and the en dash).

Tomasz (2026-09-22): no em dash anywhere - portal, report, mail. v261
swept every template and constant; this module catches what the
templates cannot: text that comes out of the database (alert messages
opened before v261, notes typed into the PMO sheets, ticket comments)
and text produced by json.dumps as the \\u escape. Every writer of a
page, a mail or a PDF passes its output through plain() once.

Pure. server/bundle/plain_text.py carries the same function
for the bundle side (which must stay importable on its own); a unit test
keeps the two identical.
"""
import re

EM = chr(0x2014)
EN = chr(0x2013)                     # v424: the en dash goes too (Tomasz: no em or en dash anywhere)
_ESC = "\\" + "u2014"                 # the JSON / Python escape, spelled so no file trips the guard
_ESC_EN = "\\" + "u2013"
_ENT = ("&" + "mdash;", "&#" + "8212;")
_ENT_EN = ("&" + "ndash;", "&#" + "8211;")
_TIGHT = re.compile("(?<=\\S)" + EM + "(?=\\S)")   # word+dash+word -> word - word


def plain(s):
    """Return ``s`` with every em dash replaced: ' - ' where it separated
    clauses (also when it was tight between two words), '-' where it stood
    alone (the 'no value' mark). v424: an en dash becomes ' - ' between
    spaces and '-' otherwise (ranges: 06:00-20:00). Anything that is not a
    str comes back untouched."""
    if not isinstance(s, str):
        return s
    if _ESC in s:
        s = s.replace(_ESC, EM)
    if _ESC_EN in s:
        s = s.replace(_ESC_EN, EN)
    for ent in _ENT:
        if ent in s:
            s = s.replace(ent, EM)
    for ent in _ENT_EN:
        if ent in s:
            s = s.replace(ent, EN)
    if EN in s:
        s = s.replace(" " + EN + " ", " - ").replace(EN, "-")
    if EM not in s:
        return s
    s = s.replace(" " + EM + " ", " - ")
    s = _TIGHT.sub(" - ", s)
    return s.replace(EM, "-")
