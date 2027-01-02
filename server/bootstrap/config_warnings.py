"""启动阶段 12：认证 / LDAP / 包市场配置告警（只告警，不阻断）。"""
from __future__ import annotations

import logging
from urllib.parse import urlsplit

from server import auth, config, ldap_auth, pack_market

logger = logging.getLogger("server.main")


def _warn_ldap_weak_transport() -> None:
    """v0.71：LDAP 明文传输或跳过证书校验，仅生产模式告警。"""
    if not ldap_auth.enabled():
        return
    plain = urlsplit(config.LDAP_SERVER_URL).scheme.lower() != "ldaps"
    no_verify = not config.LDAP_TLS_VALIDATE
    if not (plain or no_verify):
        return
    if config.MOCK_LLM:
        logger.debug("[auth] LDAP 弱传输组合（开发模式，不告警）")
        return
    reasons = []
    if plain:
        reasons.append("LDAP_SERVER_URL 使用明文 ldap://（未启用 ldaps）")
    if no_verify:
        reasons.append("LDAP_TLS_VALIDATE=false（跳过证书校验）")
    logger.warning(
        "[auth] WARNING: LDAP 已启用但%s——账号口令与目录数据可能被监听或"
        "中间人冒充。生产环境请使用 ldaps:// 并保持 LDAP_TLS_VALIDATE=true；"
        "仅本地目录调试可忽略本告警。", "，且".join(reasons))


def warn_configuration() -> None:
    # v0.17.4（安全审计 F2）：SSO 身份头必须配合受信代理白名单才生效；
    # 配置了身份头却没配白名单 = 身份头永远不生效（fail-closed），启动时明确告警
    if auth.enabled() and config.AUTH_IDENTITY_HEADER and not config.AUTH_PROXY_ALLOWED_IPS:
        logger.warning("[auth] WARNING: 已配置 AUTH_IDENTITY_HEADER 但未配置"
                       " AUTH_PROXY_ALLOWED_IPS——身份头将被忽略（fail-closed，防伪造）。"
                       "请在 .env 配置受信代理来源 IP 白名单后重启，SSO 身份头才会生效。")
    # v0.17.11（评审）：部门头嵌套在身份头分支内读取——只配部门头不配身份头时
    # 永不生效且无提示，运维难以自查；按 fail-closed 配置须明确告警的惯例补提示
    if auth.enabled() and config.AUTH_IDENTITY_DEPARTMENT_HEADER \
            and not config.AUTH_IDENTITY_HEADER:
        logger.warning("[auth] WARNING: 已配置 AUTH_IDENTITY_DEPARTMENT_HEADER 但未配置"
                       " AUTH_IDENTITY_HEADER——部门头不会被读取（部门头随身份头一同生效），"
                       "SSO 部门透传未启用。")
    # v0.17.42（PLAN #4 Cookie 生产化，rereview P2，用户裁决 a）：认证开启但
    # 未开 AUTH_COOKIE_SECURE 时启动告警——pap_token 不带 Secure 会在 HTTP 明文
    # 链路回传凭据。不阻断启动（本地 HTTP 开发场景合法），与 SSO 白名单告警同一
    # 惯例；Secure 是浏览器侧语义，反向代理终止 TLS 时 Agent 可继续监听 HTTP。
    if auth.enabled() and not config.AUTH_COOKIE_SECURE:
        logger.warning("[auth] WARNING: 认证已开启但 AUTH_COOKIE_SECURE=false——"
                       "pap_token Cookie 未带 Secure，HTTP 明文链路上凭据有窃取风险。"
                       "生产 HTTPS 部署（含反向代理终止 TLS 的场景）请在 .env 设置"
                       " AUTH_COOKIE_SECURE=true；仅本地 HTTP 开发可忽略本告警。")
    # v0.71：LDAP 明文传输或跳过证书校验——生产模式（真实模型）下启动告警
    _warn_ldap_weak_transport()
    if (getattr(config, "PACK_MARKET_ALLOW_INSECURE_HTTP", False)
            and pack_market.remote_index_uses_insecure_http()):
        logger.warning(
            "[pack_market] WARNING: PACK_MARKET_ALLOW_INSECURE_HTTP=true 且"
            " PACK_MARKET_REMOTE_INDEX_URL 使用明文 http——索引与同源包下载"
            "链路可被监听/篡改（仍受 sha256、签名与审批保护）。生产环境请"
            "改用 https，仅内网兼容场景可忽略本告警。")
