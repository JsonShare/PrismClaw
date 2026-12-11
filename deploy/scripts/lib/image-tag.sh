#!/usr/bin/env bash
# 业务镜像 tag 的唯一产生地。被 build-images.sh / update-stack.sh `source`，Makefile 转调。
#
# 格式：YYYYMMDD-<7 位短 sha>[-dirty]
#   日期    运维一眼看出构建时间，「回滚到前天那版」不用翻记录
#   短 sha  同一份代码永远同一个 tag；同日多次构建互不覆盖，能定位到 commit
#   -dirty  工作区有未提交改动时显式标注：镜像里存在 git 里没有的代码，
#           这种镜像不该被当成正式发布版，也不能靠 tag 假装干净
#
# 为什么不用手工版本号（1.0.0.0）：tag 与「里面是什么代码」没有任何绑定，升号靠人记，
# 忘了就是重建覆盖同名 tag、内容变了而 tag 没变。为什么不用纯日期（20261211）：
# 同日第二次构建会抢走第一次的 tag，事故时无法回滚到「今天上午那版」，且答不出 commit。
#
# 无 .git（tar 包部署、CI 浅克隆漏配 depth）时退化为 YYYYMMDD-nogit 并告警：
# 宁可 tag 难看，也不能静默回退到固定版本号——那正是「忘了升版本」的源头。
#
# 已存在 PRISMCLAW_TAG 一律沿用，这是三条逃生口：手工指定、CI 注入、回滚到旧 tag。

_prismclaw_lib_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
_prismclaw_repo_root="$(cd "${_prismclaw_lib_dir}/../../.." && pwd)"

if [ -z "${PRISMCLAW_TAG:-}" ]; then
    _prismclaw_stamp="$(date +%Y%m%d)"
    if _prismclaw_sha="$(git -C "${_prismclaw_repo_root}" rev-parse --short=7 HEAD 2>/dev/null)"; then
        _prismclaw_suffix=""
        if [ -n "$(git -C "${_prismclaw_repo_root}" status --porcelain 2>/dev/null)" ]; then
            _prismclaw_suffix="-dirty"
        fi
        PRISMCLAW_TAG="${_prismclaw_stamp}-${_prismclaw_sha}${_prismclaw_suffix}"
    else
        PRISMCLAW_TAG="${_prismclaw_stamp}-nogit"
        echo "→ 警告：${_prismclaw_repo_root} 不是 git 仓库，镜像 tag 退化为 ${PRISMCLAW_TAG}（无法定位 commit）" >&2
    fi
    unset _prismclaw_stamp _prismclaw_sha _prismclaw_suffix
fi

export PRISMCLAW_TAG
unset _prismclaw_lib_dir _prismclaw_repo_root
