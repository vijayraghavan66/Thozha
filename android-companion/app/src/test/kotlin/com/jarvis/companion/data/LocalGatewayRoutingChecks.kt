package com.jarvis.companion.data

import java.net.InetAddress

object LocalGatewayRoutingChecks {
    @JvmStatic
    fun main(args: Array<String>) {
        fun check(value: Boolean, message: String) {
            if (!value) error(message)
        }

        val endpoint = LocalGatewayEndpoint("thozha-mac.local", 8443, InetAddress.getByName("192.168.1.8"))
        check(endpoint.httpsBaseUrl() == "https://192.168.1.8:8443", "Wi-Fi must connect to the DNS-SD resolved private IP")
        check(selectLocalGatewayEndpoint(loopbackReachable = true, cachedOrDiscovered = endpoint, allowCleartextLoopback = true) == null, "Explicit debug USB loopback must keep priority over cached Wi-Fi")
        check(selectLocalGatewayEndpoint(loopbackReachable = true, cachedOrDiscovered = endpoint) == endpoint, "An untrusted listener on localhost must not override pinned HTTPS")
        check(selectLocalGatewayEndpoint(loopbackReachable = false, cachedOrDiscovered = endpoint) == endpoint, "Pinned Wi-Fi endpoint should be used when USB is unavailable")
        check(shouldFailClosedLoopbackBearer(true, true, false, false), "A reachable but unpinned localhost listener must not receive a bearer token")
        check(!shouldFailClosedLoopbackBearer(true, true, false, true), "A pinned HTTPS endpoint can carry the paired bearer")
        check(!shouldFailClosedLoopbackBearer(true, true, true, false), "Explicit debug Local USB may use its ADB-reversed loopback endpoint")
        val savedWifiBase = "https://thozha-mac.local:8443"
        check(
            selectCompanionApiBaseUrl(savedWifiBase, true, true, false, true, true) == USB_REVERSE_API_BASE_URL,
            "Selected Local USB mode should use the paired Mac loopback API when reverse is reachable",
        )
        check(
            selectCompanionApiBaseUrl(savedWifiBase, true, true, false, true, false) == savedWifiBase,
            "Local USB mode should retain the pinned TLS endpoint when reverse is unavailable",
        )
        check(
            selectCompanionApiBaseUrl(savedWifiBase, false, true, false, true, true) == savedWifiBase,
            "A different transport mode must not be overridden by a reachable USB port",
        )
        check(
            selectCompanionApiBaseUrl(savedWifiBase, true, true, false, false, true) == savedWifiBase,
            "USB override must not be selected without the existing paired credential",
        )
        check(
            selectCompanionApiBaseUrl(savedWifiBase, true, false, false, true, true) == savedWifiBase,
            "USB override must not replace a non-local or unpinned saved endpoint",
        )
        val savedUsbBase = "http://127.0.0.1:18557"
        check(
            selectCompanionApiBaseUrl(savedUsbBase, true, false, true, true, true) == USB_REVERSE_API_BASE_URL,
            "Explicit Local USB mode must prefer the authorized ADB reverse path for a saved loopback URL even if a Wi-Fi pin is also stored",
        )
        check(
            selectCompanionApiBaseUrl(savedUsbBase, true, false, true, true, false) == savedUsbBase,
            "A saved loopback URL must not be redirected when the ADB reverse port is unavailable",
        )
        check(
            selectCompanionApiBaseUrl(savedUsbBase, false, false, true, true, true) == savedUsbBase,
            "A saved loopback URL must not override a non-USB transport selection",
        )
        val signedFallback = endpointFromSignedAddress(
            LocalGatewayPin("thozha-mac.local", 8443, "sha256:" + "a".repeat(64), "192.168.1.8"),
        )
        check(signedFallback?.httpsBaseUrl() == "https://192.168.1.8:8443", "Signed loopback-provided IP should be usable when mDNS is blocked")
        val signedCandidate = signedAddressGateway(
            LocalGatewayPin("thozha-mac.local", 8443, "sha256:" + "a".repeat(64), "192.168.1.8"),
            1234L,
        )
        check(signedCandidate?.serviceId?.startsWith("signed-endpoint:") == true, "WSS should have a signed endpoint fallback when DNS-SD is unavailable")
        check(validateGatewayAgainstPin(signedCandidate!!, LocalGatewayPin("thozha-mac.local", 8443, "sha256:" + "a".repeat(64), "192.168.1.8")).isNotEmpty(), "Signed WSS fallback must still match the pinned host, port, protocol and private address")
        val dnsCandidate = signedCandidate.copy(serviceId = "_jarvis-companion._tcp.|Jarvis Companion")
        check(canReplaceGatewayCandidate(signedCandidate, dnsCandidate), "A DNS-SD candidate may replace the signed address hint")
        check(!canReplaceGatewayCandidate(dnsCandidate, dnsCandidate.copy(serviceId = "_jarvis-companion._tcp.|attacker")), "A different DNS-SD service must not replace the selected service")
        check(
            endpointFromSignedAddress(LocalGatewayPin("thozha-mac.local", 8443, "sha256:" + "a".repeat(64), "8.8.8.8")) == null,
            "A public address must never be used as the local gateway fallback",
        )
        check(isAllowedPrivateGatewayAddress(InetAddress.getByName("192.168.1.8")), "RFC1918 gateway address should be accepted")
        check(isAllowedPrivateGatewayAddress(InetAddress.getByName("fd12::1")), "ULA gateway address should be accepted")
        check(classifyGatewayFailure(listOf(java.net.ConnectException("redacted"))) == "tcp_connect", "Connection refusal must be diagnosed before TLS")
        check(classifyGatewayFailure(listOf(javax.net.ssl.SSLHandshakeException("redacted"))) == "tls_validation_or_handshake", "TLS failures must be distinguished from TCP failures")
        check(classifyGatewayFailure(listOf(java.net.UnknownHostException("redacted"))) == "dns_resolution", "DNS failures must be distinguished from TCP failures")
        listOf("127.0.0.1", "8.8.8.8", "169.254.1.1", "100.64.0.1", "224.0.0.1", "::1", "fe80::1").forEach { host ->
            check(!isAllowedPrivateGatewayAddress(InetAddress.getByName(host)), "Non-private address $host must be rejected")
        }
        check(
            LocalGatewayTls.matchesDnsSubjectAlternativeName(listOf(listOf(2, "thozha-mac.local")), "thozha-mac.local"),
            "Exact DNS SAN should be accepted",
        )
        check(
            !LocalGatewayTls.matchesDnsSubjectAlternativeName(listOf(listOf(2, "attacker.local")), "thozha-mac.local"),
            "Mismatched DNS SAN must be rejected",
        )
        check(
            !LocalGatewayTls.matchesDnsSubjectAlternativeName(listOf(listOf(2, "*.local")), "thozha-mac.local"),
            "Wildcard DNS SAN must be rejected",
        )
        check(
            !LocalGatewayTls.matchesDnsSubjectAlternativeName(listOf(listOf(1, "thozha-mac.local")), "thozha-mac.local"),
            "Common-name/RFC822 SAN must not be treated as a DNS SAN",
        )
        println("Local Wi-Fi routing and pinned DNS-name checks passed.")
    }
}
