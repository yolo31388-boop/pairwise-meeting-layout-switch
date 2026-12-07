import pytest
import web.meetinglayout as mod

CASES = [
    ("mtl_share_priority", (1,)),
    ("mtl_content_ratio", (1,)),
    ("mtl_placeholder_avatar", (1,)),
    ("mtl_join_relayout", (1,)),
    ("mtl_landscape_safe", (1,)),
    ("mtl_transition", (1,)),
    ("load_meetinglayout", (1,)),
    ("build_meetinglayout", (1,)),
    ("render_meetinglayout", (1,)),
    ("validate_meetinglayout", (1,)),
    ("metrics_meetinglayout", (1,)),
    ("audit_meetinglayout", (1,)),
    ("fallback_meetinglayout", (1,)),
    ("determinism_meetinglayout", (1,)),
    ("replay_meetinglayout", (1,)),
]

@pytest.mark.parametrize("fn_name,args", CASES)
def test_contract(fn_name, args):
    fn = getattr(mod, fn_name)
    assert fn(*args) is not None
