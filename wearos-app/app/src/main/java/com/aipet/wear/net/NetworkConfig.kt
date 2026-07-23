package com.aipet.wear.net

/**
 * Server address the watch connects to. OPE-197 added [MdnsDiscovery], which
 * resolves server.py's `_aipet._tcp.local.` registration at startup and
 * calls [update] with the discovered host/port — that's the normal path now.
 *
 * The hardcoded [FALLBACK_HOST]/[FALLBACK_PORT] below only matter if
 * discovery fails or times out (see MainActivity's discovery-timeout
 * handling), in which case the app falls back to whatever was last known to
 * work. Update it manually if that ever goes stale (check with
 * `ipconfig getifaddr en0` on the Mac) — but this should be the rare path,
 * not the common one, now that discovery exists.
 */
object NetworkConfig {
    // Mac mini's LAN IP as of this writing (via `ipconfig getifaddr en1` —
    // en0 returned nothing, so it's on en1). This drifts on DHCP lease
    // renewal (seen going from .22 -> .23) — that's expected and fine as
    // long as mDNS discovery is working, since it re-resolves the real IP
    // on every launch. Only matters as a last-resort fallback if discovery
    // itself fails/times out.
    private const val FALLBACK_HOST = "192.168.1.23"
    private const val FALLBACK_PORT = 8765

    var SERVER_HOST: String = FALLBACK_HOST
        private set
    var SERVER_PORT: Int = FALLBACK_PORT
        private set

    /** Called by [MdnsDiscovery] once it resolves the Mac server's address. */
    fun update(host: String, port: Int) {
        SERVER_HOST = host
        SERVER_PORT = port
    }

    val WS_URL: String get() = "ws://$SERVER_HOST:$SERVER_PORT/ws/audio"
}
