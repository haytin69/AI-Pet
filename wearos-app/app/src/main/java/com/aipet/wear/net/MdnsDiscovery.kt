package com.aipet.wear.net

import android.content.Context
import android.net.nsd.NsdManager
import android.net.nsd.NsdServiceInfo
import android.net.wifi.WifiManager
import android.util.Log

/**
 * OPE-197: discovers server.py's `_aipet._tcp.local.` mDNS/Bonjour
 * registration (see server.py's register_mdns()) via Android's NsdManager,
 * instead of relying on the hardcoded LAN IP in [NetworkConfig], which
 * drifts on DHCP renewal.
 *
 * Usage: call [discover] once (e.g. from MainActivity.onCreate); on success
 * it calls [Listener.onServiceResolved] with the resolved host/port so the
 * caller can feed it into [NetworkConfig.update]. The caller is responsible
 * for enforcing a timeout (Android's NsdManager APIs don't have a built-in
 * one) and falling back to [NetworkConfig]'s hardcoded defaults if discovery
 * doesn't complete in time — mDNS over Wear OS WiFi can be flaky, and a
 * frozen "connecting" state is worse than falling back to a possibly-stale
 * IP that still lets the user retry.
 *
 * **MulticastLock (root cause of the on-device "always falls back" bug):**
 * mDNS relies on multicast UDP, and Android's WiFi power management silently
 * drops incoming multicast packets for an app unless that app is holding a
 * [WifiManager.MulticastLock]. Without it, `discoverServices()` starts fine
 * (that part is a local/unicast call) but the multicast mDNS responses from
 * the network never actually reach the process — discovery just times out
 * every time, indistinguishable from the server not being reachable at all.
 * This is the documented, standard gotcha for `NsdManager` on Android and
 * matches exactly what on-device testing found (see OPE-197 history): the
 * Mac was advertising correctly (`dns-sd -B` on the Mac itself saw it), but
 * the watch never received it. The lock is acquired here right before
 * `discoverServices()` and released in every path that ends discovery
 * (resolved, stopped, or failed to start) so it's never held longer than
 * needed.
 */
class MdnsDiscovery(context: Context) {

    companion object {
        private const val TAG = "MdnsDiscovery"

        // Must match server.py's register_mdns(): "_aipet._tcp.local." —
        // NsdManager wants the type without the trailing ".local.".
        private const val SERVICE_TYPE = "_aipet._tcp."
    }

    private val nsdManager =
        context.applicationContext.getSystemService(Context.NSD_SERVICE) as NsdManager
    private val wifiManager =
        context.applicationContext.getSystemService(Context.WIFI_SERVICE) as WifiManager

    interface Listener {
        fun onServiceResolved(host: String, port: Int)
        fun onDiscoveryFailed(reason: String)
    }

    private var discoveryListener: NsdManager.DiscoveryListener? = null
    private var multicastLock: WifiManager.MulticastLock? = null
    private var resolved = false

    private fun acquireMulticastLock() {
        if (multicastLock?.isHeld == true) return
        val lock = wifiManager.createMulticastLock("aipet-mdns-lock")
        lock.setReferenceCounted(true)
        lock.acquire()
        multicastLock = lock
        Log.d(TAG, "Multicast lock acquired")
    }

    private fun releaseMulticastLock() {
        multicastLock?.let {
            if (it.isHeld) it.release()
        }
        multicastLock = null
        Log.d(TAG, "Multicast lock released")
    }

    fun discover(listener: Listener) {
        resolved = false

        val resolveListener = object : NsdManager.ResolveListener {
            override fun onResolveFailed(serviceInfo: NsdServiceInfo, errorCode: Int) {
                Log.w(TAG, "Resolve failed for ${serviceInfo.serviceName}: error $errorCode")
            }

            override fun onServiceResolved(serviceInfo: NsdServiceInfo) {
                val host = serviceInfo.host?.hostAddress
                val port = serviceInfo.port
                Log.d(TAG, "Resolved ${serviceInfo.serviceName} -> $host:$port")
                if (host != null && !resolved) {
                    resolved = true
                    stopDiscovery()
                    listener.onServiceResolved(host, port)
                }
            }
        }

        val newDiscoveryListener = object : NsdManager.DiscoveryListener {
            override fun onDiscoveryStarted(serviceType: String) {
                Log.d(TAG, "Discovery started for $serviceType")
            }

            override fun onServiceFound(serviceInfo: NsdServiceInfo) {
                Log.d(TAG, "Service found: ${serviceInfo.serviceName} (${serviceInfo.serviceType})")
                nsdManager.resolveService(serviceInfo, resolveListener)
            }

            override fun onServiceLost(serviceInfo: NsdServiceInfo) {
                Log.w(TAG, "Service lost: ${serviceInfo.serviceName}")
            }

            override fun onDiscoveryStopped(serviceType: String) {
                Log.d(TAG, "Discovery stopped for $serviceType")
                releaseMulticastLock()
            }

            override fun onStartDiscoveryFailed(serviceType: String, errorCode: Int) {
                Log.w(TAG, "Start discovery failed for $serviceType: error $errorCode")
                discoveryListener = null
                releaseMulticastLock()
                listener.onDiscoveryFailed("start failed (error $errorCode)")
            }

            override fun onStopDiscoveryFailed(serviceType: String, errorCode: Int) {
                Log.w(TAG, "Stop discovery failed for $serviceType: error $errorCode")
                discoveryListener = null
                releaseMulticastLock()
            }
        }
        discoveryListener = newDiscoveryListener

        // Must be held before discoverServices() so multicast mDNS response
        // packets aren't dropped by WiFi power management — see the
        // MulticastLock note in the class doc above.
        acquireMulticastLock()
        nsdManager.discoverServices(SERVICE_TYPE, NsdManager.PROTOCOL_DNS_SD, newDiscoveryListener)
    }

    /** Safe to call even if discovery already stopped itself or was never started. */
    fun stopDiscovery() {
        val listener = discoveryListener
        discoveryListener = null
        if (listener == null) {
            // Discovery wasn't running, but the lock might still be held if
            // this is being called as part of an early-resolve teardown.
            releaseMulticastLock()
            return
        }
        try {
            nsdManager.stopServiceDiscovery(listener)
            // onDiscoveryStopped will fire and release the lock; releasing
            // here too in case that callback never comes (e.g. NSD service
            // already gone) so the lock can't leak held indefinitely.
        } catch (e: IllegalArgumentException) {
            // Already stopped/unregistered — fine to ignore.
        } finally {
            releaseMulticastLock()
        }
    }
}
