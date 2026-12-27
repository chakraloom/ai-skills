# Auth, identity and secure transport

Questions to settle for every topic here: who holds each key; what is encrypted and what is only signed; which channel carries each message (browser redirect or direct call); what binds a message to one request, one audience and one moment; how access ends early.

## Kerberos v5
- **Core:** password becomes a key on the client → AS-REQ with encrypted timestamp → AS returns TGT sealed under the krbtgt key plus a session key → TGS-REQ with TGT and authenticator → TGS returns a service ticket sealed under the service key → AP-REQ to the service, which verifies offline with its keytab → optional AP-REP for mutual auth.
- **Numbers:** port 88 TCP/UDP (464 for password change); clock skew 300 s; AD ticket lifetime 10 h, renewable 7 days; PBKDF2 iterations 4,096 for the aes-sha1 types and 32,768 for aes-sha2.
- **Gates:** pre-auth valid (`KDC_ERR_PREAUTH_FAILED` 24); principal known (6 client, 7 server); ticket decrypts (`KRB_AP_ERR_BAD_INTEGRITY` 31); key version present (`KRB_AP_ERR_BADKEYVER` 44); ticket not expired (32); skew (`KRB_AP_ERR_SKEW` 37); replay (`KRB_AP_ERR_REPEAT` 34); authenticator matches ticket (36).
- **Blocks:** string-to-key, credential cache, GSS-API library, AS, TGS, principal database, PAC builder, keytab, replay cache, authorization check.
- **Breaks:** golden ticket (krbtgt key), silver ticket (service key), Kerberoasting, AS-REP roasting, unconstrained delegation, clock drift, keytab version drift, oversized PAC in HTTP headers.
- **Traps:** services do not call the KDC to validate tickets; password reset does not kill issued tickets; DNS aliases change the requested SPN; krbtgt keeps the previous key, so one rotation is not enough.
- **Read:** RFC 4120, 3961, 3962, 8009, 4121, 4559, 6113; MS-KILE; MS-PAC; MIT krb5 docs.

## SAML 2.0 Web SSO
- **Core:** user hits the SP → SP stores request state and redirects with an AuthnRequest → IdP authenticates the user → IdP signs an assertion → browser POSTs the Response to the ACS URL → SP validates and creates its own session. The IdP and SP never talk directly in this profile.
- **Numbers:** `NotOnOrAfter` on the confirmation is normally a few minutes; SPs allow a small skew (often 1 to 5 minutes, product-specific); RelayState must not exceed 80 bytes per the bindings spec; HTTP-Redirect uses raw DEFLATE, then base64, then URL-encoding.
- **Gates:** Status is Success; Destination and Recipient equal the ACS URL; Issuer is a configured IdP; signature verifies with the certificate pinned from metadata, never the one inside the message; the signed element is the element being read; Audience equals the SP entityID; time window; InResponseTo matches an outstanding request; assertion ID not used before.
- **Blocks:** SP: request builder, request-state store, ACS endpoint, XML parser, signature verifier, assertion validator, replay cache, session store, metadata store. IdP: SSO endpoint, authentication, attribute release, assertion signer, signing key, directory.
- **Breaks:** XML signature wrapping; signature exclusion; replay of a stolen Response; wrong audience; expired IdP certificate; clock drift; XXE; comment truncation in NameID; Golden SAML (stolen IdP signing key).
- **Traps:** signing the Response and signing the Assertion are different things; IdP-initiated SSO has no InResponseTo, so it cannot be tied to a request; `SameSite=Lax` cookies are not sent on the cross-site POST to the ACS; logging out of the SP does not log out of the IdP; NameID formats change and break account linking.
- **Read:** OASIS SAML 2.0 Core, Bindings, Profiles, Metadata; W3C XML Signature; OWASP SAML Security Cheat Sheet; "On Breaking SAML" (USENIX Security 2012).

## OAuth 2.0 and OpenID Connect
- **Core:** client creates state, nonce and a PKCE verifier → redirect to the authorization endpoint with the S256 challenge → user signs in and consents → code returns by redirect → client exchanges code and verifier at the token endpoint → validates the ID token → calls APIs with the access token → refreshes, ideally with rotation.
- **Numbers:** code is single-use and should live at most 10 minutes; verifier is 43 to 128 characters; access tokens usually live minutes to an hour.
- **Gates:** exact redirect_uri match; state matches; code unused and bound to this client; `BASE64URL(SHA256(verifier)) == challenge` (`invalid_grant`); ID token `iss`, `aud`, `exp`, `nonce`, signature and expected `alg`; API checks audience and scope (`insufficient_scope`).
- **Blocks:** authorization endpoint, token endpoint, consent store, code store, JWKS endpoint, signing keys, refresh-token family store, client backend, resource server validator.
- **Breaks:** code interception without PKCE; mix-up attack across issuers; refresh token replay (revoke the family); token meant for another audience; open redirect; `alg` confusion.
- **Traps:** an access token is not proof of login; ID tokens are for the client, not for APIs; JWTs cannot be revoked by magic; cache JWKS but refetch on an unknown `kid`.
- **Read:** RFC 6749, 6750, 7636, 8414, 8707, 9068, 9207, 9449, 9700; OpenID Connect Core.

## TLS 1.3
- **Core:** ClientHello with key shares → ServerHello picks one → both derive handshake keys → EncryptedExtensions, Certificate, CertificateVerify, Finished (all encrypted) → client Finished → application keys. One round trip; 0-RTT possible on resumption.
- **Gates:** version and group overlap (HelloRetryRequest otherwise); chain builds to a trusted root; name matches SAN; validity dates; CertificateVerify signs the transcript; Finished MAC matches.
- **Blocks:** key schedule (HKDF), transcript hash, record layer, certificate verifier, session-ticket store.
- **Breaks:** expired or incomplete chain; name mismatch; middlebox interference; 0-RTT replay; stolen ticket keys.
- **Traps:** 0-RTT data can be replayed, so only allow idempotent requests; there is no static RSA key exchange; SNI is visible unless ECH is used; mTLS proves the client's key, not what the client may do.
- **Read:** RFC 8446, 5280, 9325.

## mTLS and SPIFFE/SPIRE
- **Core:** node attestation → workload attestation by selectors → short-lived SVID issued → mutual TLS → authorization on the SPIFFE ID.
- **Gates:** attestation evidence valid; selectors match a registration entry; SVID chains to the trust bundle; ID allowed by policy.
- **Breaks:** trust bundle not refreshed; agent down longer than the SVID lifetime; over-broad selectors.
- **Read:** SPIFFE ID, X.509-SVID and Workload API specs; SPIRE docs.

## WebAuthn and passkeys
- **Core:** server challenge → browser binds origin → authenticator checks the user and signs → server verifies with the stored public key.
- **Gates:** challenge matches; origin and RP ID hash match; user-present and user-verified flags; signature valid; signature counter behaviour.
- **Traps:** phishing resistance comes from origin binding; synced passkeys often report a counter of zero; recovery flow is the weak link.
- **Read:** W3C WebAuthn Level 2/3; FIDO CTAP2.
