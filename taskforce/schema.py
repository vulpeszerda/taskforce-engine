"""body 검증 — JSON Schema의 작은 부분집합(type·required·properties·items·enum·minLength·maxLength·anyOf). 외부 의존 없이."""

_TYPES = {
    "object": dict, "array": list, "string": str, "boolean": bool,
    "integer": int, "number": (int, float), "null": type(None),
}

# 검사에 쓰는 키워드 + 검사에 영향이 없는 설명용 키워드. 이 밖의 키워드는 무시되므로 등록 때 경고한다(issue #96).
SUPPORTED = {"type", "required", "properties", "items", "enum", "minLength", "maxLength", "anyOf"}
ANNOTATIONS = {"$schema", "$id", "$comment", "title", "description", "default", "examples"}


def validate(value, schema, path="body"):
    """틀린 곳을 문자열 목록으로 돌려준다. 빈 목록이면 통과."""
    if not schema:
        return []
    errs = []
    t = schema.get("type")
    if t:
        types = t if isinstance(t, list) else [t]
        ok = any(isinstance(value, _TYPES[x]) and not (x in ("integer", "number") and isinstance(value, bool))
                 for x in types if x in _TYPES)
        if not ok:
            return [f"{path}: {'/'.join(types)} 형식이어야 해요"]
    if "enum" in schema and value not in schema["enum"]:
        errs.append(f"{path}: {schema['enum']} 중 하나여야 해요")
    if isinstance(value, str):
        if "minLength" in schema and len(value) < schema["minLength"]:
            errs.append(f"{path}: {schema['minLength']}자 이상이어야 해요(지금 {len(value)}자)")
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            errs.append(f"{path}: {schema['maxLength']}자 이하여야 해요(지금 {len(value)}자)")
    if isinstance(value, dict):
        for req in schema.get("required", []):
            if req not in value:
                errs.append(f"{path}.{req}: 필수 필드예요")
        for k, sub in (schema.get("properties") or {}).items():
            if k in value:
                errs += validate(value[k], sub, f"{path}.{k}")
    if isinstance(value, list) and "items" in schema:
        for i, v in enumerate(value):
            errs += validate(v, schema["items"], f"{path}[{i}]")
    if schema.get("anyOf"):
        # 하위 스키마 중 하나라도 통과하면 통과. 모두 실패하면 각 오류를 한 줄로 묶는다(issue #454).
        subs = [validate(value, sub, path) for sub in schema["anyOf"]]
        if all(subs):
            errs.append(f"{path}: 다음 중 하나를 만족해야 해요 — " + " / ".join("; ".join(e) for e in subs))
    return errs


def unsupported(schema, path="body"):
    """검사하지 않고 넘어가는 키워드를 '경로: 키워드' 목록으로 돌려준다."""
    if not isinstance(schema, dict):
        return []
    out = [f"{path}: {k}" for k in schema if k not in SUPPORTED and k not in ANNOTATIONS]
    for k, sub in (schema.get("properties") or {}).items():
        out += unsupported(sub, f"{path}.{k}")
    if "items" in schema:
        out += unsupported(schema["items"], f"{path}[]")
    for i, sub in enumerate(schema.get("anyOf") or []):
        out += unsupported(sub, f"{path}.anyOf[{i}]")
    return out
