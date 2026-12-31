"""v440 - a state of The plants now filters Line by line."""
import re

import pytest

pytest.importorskip("flask")
from tests.unit.test_v427_real_portal import _get, _in, env          # noqa: E402,F401


def _home(env, user):                                                # noqa: F811
    return _get(_in(env, user), "/")


@pytest.mark.parametrize("user", ["operator", "viewer"])
def test_every_state_counts_the_rows_it_leaves(env, user):           # noqa: F811
    h = _home(env, user)
    states = re.findall(r'class="stf" data-s="(\w+)".*?<b>(\d+)</b></button>', h)
    tree = h.split('id="ptree"')[1].split("</table>")[0]
    rows = re.findall(r'<tr[^>]* data-s="(\w+)"', tree)
    assert states and sum(int(n) for _, n in states) == len(rows)
    for k, n in states:
        assert rows.count(k) == int(n)
        assert re.search(rf'<tr class="sum" data-t="{k}" hidden><td><b>Total · {n} plants?</b>', tree)
    assert tree.count('class="sum"') == len(states) + 1              # and the one of every plant, the only one shown at first


def test_the_customer_never_reads_the_fault_states(env):             # noqa: F811
    h = _home(env, "viewer")
    assert not re.search(r'data-[st]="(inverter_fault|not_producing|comm_loss)"', h)
