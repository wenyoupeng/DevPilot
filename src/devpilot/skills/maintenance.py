"""Archive obsolete review bodies, retaining decisions and hashes. Dry-run by default."""

import argparse
import sqlite3
import sys
import time
from pathlib import Path


def archive(path, days=90, backup=None):
    path = Path(path)
    if path.is_symlink() or not path.is_file() or not 7 <= days <= 3650:
        raise ValueError("请指定真实的技能数据库，保留天数需为7至3650天")
    with sqlite3.connect(path) as db:
        cutoff = time.time() - days * 86400
        rows = db.execute(
            "SELECT id,length(CAST(snapshot AS BLOB)) FROM reviews WHERE status IN ('rejected','superseded') AND updated<? AND snapshot!='{}'",
            (cutoff,),
        ).fetchall()
        report = {
            "eligible_reviews": len(rows),
            "reclaimable_bytes": sum(r[1] for r in rows),
            "applied": False,
        }
        if backup is None:
            return report
        target = Path(backup).absolute()
        if target.exists() or target.is_symlink() or any(p.is_symlink() for p in target.parents):
            raise ValueError("备份必须是不存在的新文件，且不能使用链接路径")
        fd = __import__("os").open(
            target,
            __import__("os").O_WRONLY | __import__("os").O_CREAT | __import__("os").O_EXCL,
            0o600,
        )
        __import__("os").close(fd)
        with sqlite3.connect(target) as saved:
            db.backup(saved)
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            "UPDATE reviews SET snapshot='{}' WHERE status IN ('rejected','superseded') AND updated<? AND snapshot!='{}'",
            (cutoff,),
        )
        db.commit()
        return dict(report, applied=True, backup=str(target))


def main():
    import json

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", required=True)
    parser.add_argument("--days", type=int, default=90)
    parser.add_argument("--backup", help="Supplying a new backup path explicitly applies archival")
    args = parser.parse_args()
    sys.stdout.write(
        json.dumps(archive(args.database, args.days, args.backup), ensure_ascii=False) + "\n"
    )


if __name__ == "__main__":
    main()
