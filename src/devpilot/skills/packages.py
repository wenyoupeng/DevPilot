"""Bounded data-only skill packages. Nothing in a package is executed."""

import base64
import hashlib
import io
import json
import re
import stat
import unicodedata
import zipfile
from pathlib import PurePosixPath

import yaml

MAX_ZIP = 10 * 1024 * 1024
MAX_TOTAL = 30 * 1024 * 1024
MAX_FILES = 300
MAX_TEXT = 256 * 1024
SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*\Z")


def slug(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 64 or not SLUG.fullmatch(value):
        raise ValueError("技能标识限64位小写字母、数字和单个连字符")
    return value


def file_path(value):
    if not isinstance(value, str) or not value or len(value) > 240 or "\\" in value:
        raise ValueError("无效的包内文件路径")
    parts = value.split("/")
    if len(parts) > 16 or any(
        p in ("", ".", "..")
        or p.lower() == ".git"
        or p[-1:] in (" ", ".")
        or re.search(r'[\x00-\x1f\x7f:<>"|?*]', p)
        or re.fullmatch(r"(?i)(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?", p)
        for p in parts
    ):
        raise ValueError("文件路径包含不安全名称")
    if unicodedata.normalize("NFC", value) != value:
        raise ValueError("文件路径需使用 NFC Unicode 格式")
    return value


def _normalize_item(item, seen):
    if not isinstance(item, dict):
        raise ValueError("文件需要路径和内容")
    path = file_path(item.get("path"))
    if path.casefold() in seen:
        raise ValueError("包内存在重复文件路径")
    seen.add(path.casefold())
    if isinstance(item.get("text"), str) and "data" not in item:
        raw = item["text"].encode("utf-8")
        if len(raw) > MAX_TEXT:
            raise ValueError("单个编辑文本不能超过256 KiB")
    elif isinstance(item.get("data"), str) and "text" not in item:
        if len(item["data"]) > (MAX_TOTAL * 4 // 3 + 4):
            raise ValueError("文件过大")
        try:
            raw = base64.b64decode(item["data"], validate=True)
        except (ValueError, TypeError):
            raise ValueError("无效的文件编码") from None
    else:
        raise ValueError("文件需要 text 或 base64 data，不能同时提供")
    return path, raw


def normalize_files(files):
    if not isinstance(files, list) or not 1 <= len(files) <= MAX_FILES:
        raise ValueError("技能包需要1至300个文件")
    seen, result, total = set(), [], 0
    for item in files:
        path, raw = _normalize_item(item, seen)
        total += len(raw)
        if total > MAX_TOTAL:
            raise ValueError("技能包解压后不能超过30 MiB")
        result.append(
            {
                "path": path,
                "data": base64.b64encode(raw).decode("ascii"),
                "size": len(raw),
                "sha256": hashlib.sha256(raw).hexdigest(),
            }
        )
    for path in seen:
        if any(
            parent.as_posix().casefold() in seen
            for parent in PurePosixPath(path).parents
            if str(parent) != "."
        ):
            raise ValueError("文件与目录路径冲突")
    return sorted(result, key=lambda f: f["path"])


def raw_files(files):
    return dict(iter_files(files))


def iter_files(files):
    for f in files:
        yield f["path"], base64.b64decode(f["data"], validate=True)


def read_file(files, path):
    f = next((f for f in files if f["path"] == path), None)
    return base64.b64decode(f["data"], validate=True) if f else None


def file_info(f):
    if isinstance(f.get("size"), int) and isinstance(f.get("sha256"), str):
        return {"path": f["path"], "size": f["size"], "sha256": f["sha256"]}
    raw = base64.b64decode(f["data"], validate=True)
    return {"path": f["path"], "size": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}


def credential_errors(value, request=""):
    """Scan both published metadata and model-bound text, without echoing secrets."""
    from devpilot.sync.engine import sensitive_text

    errors = []
    for field in ("slug", "title", "description", "dependencies"):
        if isinstance(value.get(field), str) and sensitive_text(value[field]):
            errors.append(field + " 疑似包含真实凭据，请移除后重试")
    if any(sensitive_text(t) for t in value.get("tags", []) if isinstance(t, str)):
        errors.append("标签疑似包含真实凭据，请移除后重试")
    if request and sensitive_text(request):
        errors.append("制作需求疑似包含真实凭据，请移除后重试")
    for f in value.get("files", []):
        if sensitive_text(f["path"]):
            errors.append("文件名疑似包含真实凭据，请移除后重试")
        if "text" in f:
            text = f["text"]
        elif "data" in f:
            try:
                text = base64.b64decode(f["data"], validate=True).decode("utf-8")
            except UnicodeError:
                continue
        else:
            continue
        if sensitive_text(text):
            errors.append(f["path"] + " 疑似包含真实凭据，请移除后重试")
    return errors


def editable(files):
    result = []
    for path, raw in iter_files(files):
        try:
            text = raw.decode("utf-8")
            if "\x00" in text or len(raw) > MAX_TEXT:
                raise ValueError()
            result.append({"path": path, "text": text})
        except (UnicodeError, ValueError):
            result.append(
                {"path": path, "data": base64.b64encode(raw).decode("ascii"), "binary": True}
            )
    return result


def previews(files, url, budget=200000):
    """Bound page responses; opaque resources are preserved by hash on save."""
    result, used = [], 0
    for f in files:
        path = f["path"]
        item = dict(file_info(f), download_url=url(path))
        try:
            if item["size"] > min(MAX_TEXT, budget - used):
                raise ValueError()
            raw = base64.b64decode(f["data"], validate=True)
            text = raw.decode("utf-8")
            if "\x00" in text:
                raise ValueError()
            item["text"] = text
            used += len(raw)
        except (UnicodeError, ValueError):
            item["preserve"] = True
        result.append(item)
    return result


class UniqueLoader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        result = {}
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=deep)
            if not isinstance(key, str) or key in result:
                raise ValueError("YAML 字段重复或键不是字符串")
            result[key] = self.construct_object(value_node, deep=deep)
        return result


def frontmatter(text):
    match = re.match(r"\A---\r?\n(.*?)\r?\n---(?:\r?\n|$)", text, re.S)
    if not match or len(match[1]) > 16000:
        raise ValueError("SKILL.md 缺少有效的 YAML frontmatter")
    try:
        if any(
            isinstance(t, (yaml.tokens.AliasToken, yaml.tokens.AnchorToken))
            for t in yaml.scan(match[1])
        ):
            raise ValueError("技能元数据不支持 YAML 别名和锚点")
        value = yaml.load(match[1], Loader=UniqueLoader)
    except (yaml.YAMLError, RecursionError):
        raise ValueError("SKILL.md 的 YAML 格式错误") from None
    if not isinstance(value, dict):
        raise ValueError("SKILL.md 元数据需要对象")
    return value, text[match.end() :]


def _link_warnings(snapshot_files):
    warnings = []
    paths = {f["path"] for f in snapshot_files}
    for path, raw in iter_files(snapshot_files):
        try:
            content = raw.decode("utf-8")
        except UnicodeError:
            continue
        if path.endswith(".md"):
            for target in re.findall(r"\]\(([^\s)#]+)(?:#[^\s)]*)?\)", content):
                if re.match(r"[a-zA-Z][a-zA-Z0-9+.-]*:", target) or target.startswith("#"):
                    continue
                from posixpath import normpath
                from urllib.parse import unquote

                ref = normpath(str(PurePosixPath(path).parent / unquote(target)))
                if ref not in paths:
                    warnings.append(path + " 引用了包外或不存在的文件：" + target)
    return warnings


def _skill_meta_errors(meta, body, slug):
    errors = []
    if meta.get("name") != slug:
        errors.append("SKILL.md 的 name 应填写为：" + slug + "；可点击“修复入口标识”")
    if (
        not isinstance(meta.get("description"), str)
        or not 1 <= len(meta["description"].strip()) <= 1024
    ):
        errors.append("description 需要1至1024个字符，描述用途及触发场景")
    if not body.strip():
        errors.append("SKILL.md 缺少操作说明")
    if "compatibility" in meta and (
        not isinstance(meta["compatibility"], str) or not 1 <= len(meta["compatibility"]) <= 500
    ):
        errors.append("compatibility 需要1至500个字符")
    for field in ("license", "allowed-tools"):
        if field in meta and not isinstance(meta[field], str):
            errors.append(field + " 必须为字符串")
    if "metadata" in meta and (
        not isinstance(meta["metadata"], dict)
        or not all(isinstance(k, str) and isinstance(v, str) for k, v in meta["metadata"].items())
    ):
        errors.append("metadata 必须是字符串到字符串的映射")
    return errors


def validate(snapshot):
    errors, warnings = credential_errors(snapshot), []
    files = {f["path"]: f for f in snapshot["files"]}
    entry = "SKILL.md" if snapshot["kind"] == "skill" else "WORKFLOW.md"
    text = ""
    try:
        if file_info(files[entry])["size"] > MAX_TEXT:
            raise ValueError("入口文档不能超过256 KiB")
        text = base64.b64decode(files[entry]["data"], validate=True).decode("utf-8")
        if "\x00" in text or not text.strip():
            raise ValueError("入口文档需为非空 UTF-8 文本且不超过256 KiB")
        if snapshot["kind"] == "skill":
            meta, body = frontmatter(text)
            errors.extend(_skill_meta_errors(meta, body, snapshot["slug"]))
        else:
            for section in ("输入", "步骤", "输出", "验收"):
                if section not in text:
                    errors.append("流程文档需要说明：" + section)
    except KeyError:
        errors.append("缺少入口文件 " + entry)
    except (ValueError, UnicodeError) as exc:
        errors.append(str(exc))
    warnings.extend(_link_warnings(snapshot["files"]))
    if any(p.startswith("scripts/") for p in files):
        warnings.append("脚本未经平台执行验证；请在本地核对依赖、权限与结果")
    return {
        "valid": not errors,
        "errors": errors,
        "warnings": list(dict.fromkeys(warnings)),
        "notice": "仅完成静态校验，不代表技能已执行或结果已验证",
    }


def import_zip(raw):
    if not isinstance(raw, bytes) or len(raw) > MAX_ZIP:
        raise ValueError("ZIP 不能超过10 MiB")
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            infos = archive.infolist()
            if len(infos) > MAX_FILES * 2 or sum(not i.is_dir() for i in infos) > MAX_FILES:
                raise ValueError("ZIP 文件数超过限制")
            files, total, names = [], 0, set()
            for info in infos:
                path = file_path(info.filename.rstrip("/") if info.is_dir() else info.filename)
                if path.casefold() in names:
                    raise ValueError("ZIP 存在重复路径")
                names.add(path.casefold())
                mode = info.external_attr >> 16
                if stat.S_IFMT(mode) not in (0, stat.S_IFDIR if info.is_dir() else stat.S_IFREG):
                    raise ValueError("ZIP 不支持链接或特殊文件")
                if info.flag_bits & 1:
                    raise ValueError("不支持加密 ZIP")
                if info.is_dir():
                    continue
                total += info.file_size
                if total > MAX_TOTAL:
                    raise ValueError("ZIP 解压后不能超过30 MiB")
                content = archive.read(info)
                files.append({"path": path, "data": base64.b64encode(content).decode("ascii")})
            if files and all("/" in f["path"] for f in files):
                roots = {f["path"].split("/")[0] for f in files}
                if len(roots) == 1 and any(
                    f["path"].split("/", 1)[1] in ("SKILL.md", "WORKFLOW.md") for f in files
                ):
                    files = [dict(f, path=f["path"].split("/", 1)[1]) for f in files]
            return normalize_files(files)
    except (zipfile.BadZipFile, RuntimeError, NotImplementedError, EOFError):
        raise ValueError("ZIP 损坏或压缩格式不支持") from None


def digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()


def manifest(snapshot):
    return {
        "kind": snapshot["kind"],
        "slug": snapshot["slug"],
        "title": snapshot["title"],
        "description": snapshot["description"],
        "tags": snapshot["tags"],
        "dependencies": snapshot["dependencies"],
        "entrypoint": "SKILL.md" if snapshot["kind"] == "skill" else "WORKFLOW.md",
        "files": [file_info(f) for f in snapshot["files"]],
        "content_sha256": digest(snapshot),
    }


def download(snapshot):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
        for path, raw in iter_files(snapshot["files"]):
            info = zipfile.ZipInfo(snapshot["slug"] + "/" + path, (2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = (
                stat.S_IFREG | (0o755 if path.startswith("scripts/") else 0o644)
            ) << 16
            archive.writestr(info, raw)
    return stream.getvalue()
