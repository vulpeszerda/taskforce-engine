import os
import tempfile
import textwrap

from taskforce.core import Engine


def project():
    d = tempfile.mkdtemp(prefix="tf-")
    return d, Engine.init(d)


def module(root, mid, accepts=(), command=None, timers=(), schemas=None, mode="oneshot", concurrency=None):
    """테스트용 모듈 디렉터리와 module.toml을 만든다."""
    md = os.path.join(root, "modules", mid)
    os.makedirs(os.path.join(md, "schemas"), exist_ok=True)
    lines = ['interface = "taskforce/1"', f'id = "{mid}"', 'version = "0.1.0"', "", "[run]",
             f"command = {list(command or ['./run'])!r}".replace("'", '"'), f'mode = "{mode}"']
    if concurrency is not None:
        lines.append(f"concurrency = {concurrency}")
    lines.append("")
    for k in accepts:
        lines.append("[[accepts]]")
        lines.append(f'kind = "{k}"')
        if schemas and k in schemas:
            p = os.path.join(md, "schemas", f"{k}.json")
            with open(p, "w") as f:
                f.write(schemas[k])
            lines.append(f'schema = "schemas/{k}.json"')
        lines.append("")
    for name, every in timers:  # every 자리에 "cron:<식>"을 주면 cron 일정
        spec = f'cron = "{every[5:]}"' if every.startswith("cron:") else f'every = "{every}"'
        lines += ["[[timers]]", f'name = "{name}"', spec, ""]
    p = os.path.join(md, "module.toml")
    with open(p, "w") as f:
        f.write("\n".join(lines))
    return md, p


def script(md, name, body):
    p = os.path.join(md, name)
    with open(p, "w") as f:
        f.write(textwrap.dedent(body).lstrip())
    os.chmod(p, 0o755)
    return p
