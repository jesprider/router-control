from screentime.tv import watch
from screentime.tv.watch import Watch, observe, restored, should_end

W = Watch("session", 1)


def run(w, *events):
    for seen, now in events:
        w = observe(w, seen, now)
    return w


def test_waits_match_spec():
    assert (watch.REPORTED_WAIT, watch.LOST_WAIT) == (60, 180)


def test_never_on_never_ends():
    w = run(W, ("lost", 0), ("off", 10), ("lost", 1000))
    assert w == W and not should_end(w, 100_000)


def test_reported_off_ends_after_60s_at_the_report():
    w = run(W, ("on", 100), ("off", 103), ("lost", 110), ("lost", 160))
    assert w.last_on_at == 103
    assert not should_end(w, 162) and should_end(w, 163)


def test_lost_ends_after_180s_at_last_known_on():
    w = run(W, ("on", 100), ("lost", 112))
    assert w.last_on_at == 100
    assert not should_end(w, 291) and should_end(w, 292)


def test_back_on_within_the_wait_carries_on():
    for off in ("off", "lost"):
        w = run(W, ("on", 100), (off, 105), ("on", 150))
        assert w == Watch("session", 1, last_on_at=150) and not should_end(w, 10_000)


def test_lost_then_reported_off_keeps_the_first_moment():
    w = run(W, ("on", 100), ("lost", 110), ("off", 140))
    assert (w.last_on_at, w.off) == (100, "reported")
    assert not should_end(w, 169) and should_end(w, 170)


def test_restored_waits_from_the_restart():
    w = restored("unlock", 7, 100, 5000)
    assert not should_end(w, 5179) and should_end(w, 5180) and w.last_on_at == 100
    assert should_end(observe(w, "off", 5010), 5060)
    assert not should_end(observe(w, "on", 5010), 9000)
