#!/usr/bin/env bash
# Run only from a root-owned, SHA256-verified release snapshot.
set -euo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
id=/usr/bin/id
stat=/usr/bin/stat
install=/usr/bin/install
chown=/usr/bin/chown
getent=/usr/bin/getent
git=/usr/bin/git
docker=/usr/bin/docker
systemctl=/usr/bin/systemctl
sed=/usr/bin/sed
chmod=/usr/bin/chmod
dirname=/usr/bin/dirname
readlink=/usr/bin/readlink
ln=/usr/bin/ln
rm=/usr/bin/rm
[[ $($id -u) == 0 ]] || exit 1
src=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
release_root=$(dirname -- "$src")
# 发布快照根目录是 root 私有的 700 目录；JobWorker 子目录本身为快照默认权限。
[[ -d "$src" && ! -L "$src" && $($stat -c %u "$src") == 0 ]] || exit 1
[[ ! -L "$release_root" && $($stat -c %u "$release_root") == 0 && $($stat -c %a "$release_root") == 700 ]] || exit 1
[[ -f /opt/devpilot/.kb-mcp-managed && ! -L /opt/devpilot ]] || exit 1
$getent group docker >/dev/null || exit 1
SERVICE_USER="${DEVPILOT_SERVICE_USER:-}"
if [[ -z "$SERVICE_USER" ]]; then
    if $getent passwd kb-mcp >/dev/null && ! $getent passwd devpilot >/dev/null; then SERVICE_USER=kb-mcp; else SERVICE_USER=devpilot; fi
fi
$getent passwd "$SERVICE_USER" >/dev/null || exit 1

# 容器只允许进入 internal 网络 rd-egress；模型流量经 devpilot-rd-proxy 的 socat 转发器出网。
if ! $docker network inspect rd-egress >/dev/null 2>&1; then
    $docker network create --internal --subnet=192.0.2.0/24 rd-egress
fi

rd_root=/var/lib/devpilot/rd-runtime
if [[ -d /var/lib/kb-rd && ! -d "$rd_root" ]]; then rd_root=/var/lib/kb-rd; fi
$install -d -o $SERVICE_USER -g $SERVICE_USER -m 700 "$rd_root" "$rd_root/cli-enrollment"

# 容器 uid:gid 必须等于任务工作区属主 $SERVICE_USER，挂载目录才读写得动；仍是明确的非 root。
rd_uid=$($id -u $SERVICE_USER)
rd_gid=$($id -g $SERVICE_USER)
$install -o root -g root -m 644 "$src/runtime-config.json" "$rd_root/runtime-config.json"
$sed -i -E 's/"user": "[0-9]+:[0-9]+"/"user": "'"$rd_uid:$rd_gid"'"/' "$rd_root/runtime-config.json"

context="$rd_root/image-context"
$install -d -o $SERVICE_USER -g $SERVICE_USER -m 700 "$context" "$context/bin" "$context/etc" "$context/usr" "$context/usr/bin"
$install -o $SERVICE_USER -g $SERVICE_USER -m 600 "$src/image-context/Dockerfile" "$context/Dockerfile"
# 镜像内账号按宿主机 $SERVICE_USER 的 uid:gid 生成，与 runtime-config 的 policy.user 保持一致。
printf 'rd:x:%s:%s:rd task user:/workspace:/bin/false\n' "$rd_uid" "$rd_gid" > "$context/etc/passwd"
printf 'rd:x:%s:\n' "$rd_gid" > "$context/etc/group"
$chown $SERVICE_USER:$SERVICE_USER "$context/etc/passwd" "$context/etc/group"
$chmod 600 "$context/etc/passwd" "$context/etc/group"

# 执行器与 busybox 是静态二进制，从宿主机已核实位置复制；缺源文件即失败。
# 镜像内非 root 用户要执行它们，权限必须是 755。
devin_src=/home/agentops/.local/share/devin/cli/_versions/current/bin/devin
devin_dst="$context/usr/bin/devin"
if [[ -f "$devin_src" && ( ! -f "$devin_dst" || "$devin_src" -nt "$devin_dst" ) ]]; then
    $install -o $SERVICE_USER -g $SERVICE_USER -m 755 "$devin_src" "$devin_dst"
fi
if [[ ! -f "$devin_dst" ]]; then
    printf '缺少 devin 静态二进制：%s\n' "$devin_src" >&2
    exit 1
fi
busybox_src=/bin/busybox
busybox_dst="$context/bin/busybox"
if [[ ! -f "$busybox_src" ]]; then
    printf '缺少 /bin/busybox，请先安装：apt install busybox-static\n' >&2
    exit 1
fi
if [[ ! -f "$busybox_dst" || "$busybox_src" -nt "$busybox_dst" ]]; then
    $install -o $SERVICE_USER -g $SERVICE_USER -m 755 "$busybox_src" "$busybox_dst"
fi

# codex 版本目录随升级变化，从已核对的符号链接解析 vendor 根目录后按镜像布局复制。
codex_link=/home/agentops/.local/bin/codex
codex_vendor=$($dirname -- "$($dirname -- "$($readlink -f "$codex_link" 2>/dev/null)" 2>/dev/null)" 2>/dev/null)
# 目录在镜像内归 root 所有，任务容器以非 root 运行，必须允许其它用户穿越。
$install -d -o $SERVICE_USER -g $SERVICE_USER -m 755 "$context/opt" "$context/opt/codex" "$context/opt/codex/bin" "$context/opt/codex/codex-path" "$context/opt/codex/codex-resources"
if [[ -f "$codex_vendor/bin/codex" ]]; then
    for item in bin/codex bin/codex-code-mode-host codex-path/rg codex-resources/bwrap; do
        if [[ ! -f "$context/opt/codex/$item" || "$codex_vendor/$item" -nt "$context/opt/codex/$item" ]]; then
            $install -o $SERVICE_USER -g $SERVICE_USER -m 755 "$codex_vendor/$item" "$context/opt/codex/$item"
        fi
    done
fi
if [[ ! -f "$context/opt/codex/bin/codex" ]]; then
    printf '缺少 codex 静态二进制：%s\n' "$codex_link" >&2
    exit 1
fi
if [[ ! -L "$context/usr/bin/codex" ]]; then
    $rm -f "$context/usr/bin/codex"
    $ln -s /opt/codex/bin/codex "$context/usr/bin/codex"
    $chown -h $SERVICE_USER:$SERVICE_USER "$context/usr/bin/codex"
fi

# sh 与常用命令链接到 busybox，执行器的 shell 工具才能工作；链接内容恒定不计入指纹。
for app in $("$context/bin/busybox" --list 2>/dev/null); do
    [[ "$app" == "busybox" || -e "$context/bin/$app" || -L "$context/bin/$app" ]] && continue
    $ln -s busybox "$context/bin/$app"
done
$chown -h $SERVICE_USER:$SERVICE_USER "$context/bin/"* 2>/dev/null || true

# git 与 python 在任务容器里默认可用：复制宿主机已核实的二进制、运行库目录和 ldd 解析出的
# 全部动态库（按 ldd 输出路径实体化为普通文件，绕开 usrmerge 链接层），整个目录计入镜像指纹。
# 刷新时删除 .runtime-manifest 后重跑。
runtime_root="$context/runtime-root"
if [[ ! -f "$runtime_root/.runtime-manifest" ]]; then
    for anchor in /usr/bin/git /usr/bin/python3.12 /usr/lib/python3.12 /usr/lib/git-core; do
        [[ -e "$anchor" ]] || { printf '缺少运行库锚点：%s\n' "$anchor" >&2; exit 1; }
    done
    staging="$context/.runtime-root.tmp"
    $rm -rf "$staging" "$runtime_root"
    $install -d -o root -g root -m 755 "$staging"
    cp -a --parents /usr/bin/git /usr/bin/python3 /usr/bin/python3.12 \
        /usr/lib/git-core /usr/lib/python3.12 /usr/share/git-core "$staging"
    find "$staging" \( -type f -o -type l \) -print0 | \
    while IFS= read -r -d '' elf; do ldd "$elf" 2>/dev/null || :; done | \
    awk '{for (i = 1; i <= NF; i++) if ($i ~ /^\//) print $i}' | sort -u | \
    while IFS= read -r resolved; do
        $install -D -m 755 "$($readlink -f "$resolved")" "$staging$resolved"
    done
    $install -d -o root -g root -m 1777 "$staging/tmp"
    dpkg-query -W -f='${Package}=${Version}\n' git python3.12 2>/dev/null | sort > "$staging/.runtime-manifest" || :
    mv "$staging" "$runtime_root"
    $chown -R $SERVICE_USER:$SERVICE_USER "$runtime_root"
fi

# clone 源用 $SERVICE_USER 可读的 /opt/devpilot 副本；已存在的 origin 由管理员手动 fetch 刷新。
rd_dir=/var/lib/devpilot/rd
origin="$rd_dir/origin"
$install -d -o $SERVICE_USER -g $SERVICE_USER -m 700 "$rd_dir"
if [[ ! -d "$origin" ]]; then
    $git -c safe.directory=/opt/devpilot/devpilot clone --no-local --single-branch --branch main /opt/devpilot/devpilot "$origin"
    $chown -R $SERVICE_USER:$SERVICE_USER "$origin"
fi

# 凭据不随安装脚本复制；Worker 运行前由管理员手工放置。
if [[ ! -d "$rd_root/cli-enrollment/devin" ]]; then
    printf '请手动放置 0600 属主 $SERVICE_USER 的 credentials.toml：%s\n' "$rd_root/cli-enrollment/devin/.local/share/devin/credentials.toml" >&2
fi

# 交付远端推送使用 $SERVICE_USER 专用 deploy key；公钥由管理员登记到 Gitee 仓库部署公钥。
deploy_dir="$rd_root/deploy-key"
$install -d -o $SERVICE_USER -g $SERVICE_USER -m 700 "$deploy_dir"
if [[ ! -f "$deploy_dir/id_ed25519" ]]; then
    sudo -u $SERVICE_USER ssh-keygen -q -t ed25519 -N '' -C 'devpilot-rd-worker delivery' -f "$deploy_dir/id_ed25519"
    $chmod 600 "$deploy_dir/id_ed25519"
    $chmod 644 "$deploy_dir/id_ed25519.pub"
fi
if [[ ! -f "$deploy_dir/known_hosts" ]]; then
    scan=$(mktemp)
    if ssh-keyscan -t ed25519,ecdsa,rsa gitee.com github.com gitlab.com 2>/dev/null | sort -u > "$scan" && [[ -s "$scan" ]]; then
        $install -o $SERVICE_USER -g $SERVICE_USER -m 644 "$scan" "$deploy_dir/known_hosts"
    else
        printf '无法获取代码托管平台主机密钥，请手动写入：%s\n' "$deploy_dir/known_hosts" >&2
    fi
    rm -f "$scan"
fi

$install -o root -g root -m 644 "$src/devpilot-rd-proxy.service" /etc/systemd/system/devpilot-rd-proxy.service
$install -o root -g root -m 644 "$src/devpilot-rd-worker.service" /etc/systemd/system/devpilot-rd-worker.service
if [[ "$SERVICE_USER" != devpilot ]]; then
    $sed -i -e "s/^User=.*/User=$SERVICE_USER/" -e "s/^Group=.*/Group=$SERVICE_USER/" /etc/systemd/system/devpilot-rd-worker.service
fi
$systemctl daemon-reload
$systemctl enable --now devpilot-rd-proxy.service devpilot-rd-worker.service
$systemctl disable --now kb-rd-proxy.service kb-rd-worker.service 2>/dev/null || true
$rm -f /etc/systemd/system/kb-rd-proxy.service /etc/systemd/system/kb-rd-worker.service
$systemctl daemon-reload
$systemctl is-active --quiet devpilot-rd-proxy.service
$systemctl is-active --quiet devpilot-rd-worker.service
$systemctl --no-pager status devpilot-rd-worker.service
printf '%s\n' '研发组 Worker 已启用。'
printf '%s\n%s\n' '交付 deploy key 公钥（登记到 Gitee 仓库 部署公钥 并允许写权限）：' "$(cat "$deploy_dir/id_ed25519.pub")"
