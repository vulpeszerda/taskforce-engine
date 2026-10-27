"""정기 일정의 cron 식 — 5필드(분 시 일 월 요일), 엔진이 도는 머신의 지역 시각 기준(INTERFACE 2절 [[timers]]).

지원: `*` · 숫자 · 범위 `a-b` · 목록 `a,b` · 간격 `*/n`·`a-b/n` · 월 이름(JAN~DEC) · 요일 이름(SUN~SAT, 0과 7 = 일요일).
일과 요일이 둘 다 `*`가 아니면 표준 cron처럼 둘 중 하나만 맞아도 된다.
"""
import datetime as _dt

_MON = {n: i for i, n in enumerate("JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC".split(), 1)}
_DOW = {n: i for i, n in enumerate("SUN MON TUE WED THU FRI SAT".split())}
_FIELDS = (("분", 0, 59, {}), ("시", 0, 23, {}), ("일", 1, 31, {}), ("월", 1, 12, _MON), ("요일", 0, 7, _DOW))


class CronError(ValueError):
    pass


def _num(tok, names, label):
    t = tok.upper()
    if t in names:
        return names[t]
    if not t.isdigit():
        raise CronError(f"{label} 필드의 값이 아니에요: {tok!r}")
    return int(t)


def _field(text, label, lo, hi, names):
    out = set()
    for part in text.split(","):
        rng, _, step = part.partition("/")
        step = int(step) if step else 1
        if step < 1:
            raise CronError(f"{label} 필드의 간격은 1 이상이어야 해요: {part!r}")
        if rng == "*":
            a, b = lo, hi
        elif "-" in rng:
            x, y = rng.split("-", 1)
            a, b = _num(x, names, label), _num(y, names, label)
        else:
            a = _num(rng, names, label)
            b = hi if "/" in part else a
        if not (lo <= a <= hi and lo <= b <= hi) or a > b:
            raise CronError(f"{label} 필드 범위({lo}~{hi})를 벗어났어요: {part!r}")
        out.update(range(a, b + 1, step))
    return out


def parse(expr):
    """cron 식을 검사해 (분, 시, 일, 월, 요일, 일 제한 여부, 요일 제한 여부)로 돌려준다."""
    parts = str(expr).split()
    if len(parts) != 5:
        raise CronError(f"cron 식은 5필드(분 시 일 월 요일)여야 해요: {expr!r}")
    sets = [_field(p, label, lo, hi, names) for p, (label, lo, hi, names) in zip(parts, _FIELDS)]
    dow = {d % 7 for d in sets[4]}
    return sets[0], sets[1], sets[2], sets[3], dow, parts[2] != "*", parts[4] != "*"


def next_after(expr, ts):
    """ts(epoch 초) 이후 처음 맞는 시각(epoch 초, 분 단위)."""
    mins, hours, days, months, dows, dom_r, dow_r = parse(expr)
    t = _dt.datetime.fromtimestamp(ts).replace(second=0, microsecond=0) + _dt.timedelta(minutes=1)
    limit = t + _dt.timedelta(days=366 * 5)
    while t < limit:
        if t.month not in months:
            t = (t.replace(day=1, hour=0, minute=0) + _dt.timedelta(days=32)).replace(day=1)
            continue
        dom_ok, dow_ok = t.day in days, (t.isoweekday() % 7) in dows
        if not ((dom_ok or dow_ok) if (dom_r and dow_r) else (dom_ok and dow_ok)):
            t = t.replace(hour=0, minute=0) + _dt.timedelta(days=1)
            continue
        if t.hour not in hours:
            t = t.replace(minute=0) + _dt.timedelta(hours=1)
            continue
        if t.minute not in mins:
            t += _dt.timedelta(minutes=1)
            continue
        return t.timestamp()
    raise CronError(f"5년 안에 맞는 시각이 없어요: {expr!r}")
