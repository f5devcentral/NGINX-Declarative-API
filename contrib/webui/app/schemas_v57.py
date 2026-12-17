"""NGINX Declarative API v5.7 Pydantic models and semantic cross-reference validator.

Mirrors ``src/V5_7_NginxConfigDeclaration.py`` and the cross-reference checks in
``src/V5_7_ConfigBuilder.py`` / ``src/v5_7/NIMNAPUtils.py`` so that ``contrib/webui`` can run
as a self-contained container (build context ``contrib/webui/.``) while guaranteeing 100%
compatibility with the v5.7 Declarative API schema (including ``extra="forbid"``).
"""

from __future__ import annotations

import base64
import ipaddress
import re
from typing import Any, List, Literal, Optional
from urllib.parse import urlparse

from pydantic import BaseModel, Field, HttpUrl, TypeAdapter, ValidationError, model_validator

ALPHANUM_REGEXP = r"^[a-zA-Z0-9\ \-\_]+$"
FQDN_REGEX = re.compile(
    r"^(?=.{1,253}$)"
    r"(?:(?!-)[A-Za-z0-9-]{1,63}(?<!-)\.)+"
    r"(?!-)(?!\d+$)[A-Za-z0-9-]{2,63}(?<!-)$"
)
PortMode = Literal["none", "optional", "optional_no_wildcard", "required"]


def is_base64(value: str) -> bool:
    """Return True if *value* is strict canonical Base64."""
    if not value:
        return False
    try:
        return base64.b64encode(base64.b64decode(value)) == bytes(value, "utf-8")
    except Exception:
        return False


def encode_b64(text: str) -> str:
    """Encode UTF-8 text as single-line Base64."""
    return base64.b64encode(text.encode("utf-8")).decode("utf-8")


def _is_valid_port(port_str: str) -> bool:
    if not port_str.isascii() or not port_str.isdigit():
        return False
    if len(port_str) > 1 and port_str.startswith("0"):
        return False
    return 1 <= int(port_str) <= 65535


def _is_valid_address(host: str, allow_wildcard: bool = False) -> bool:
    if allow_wildcard and host == "*":
        return True
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        pass
    candidate = host[:-1] if host.endswith(".") else host
    if not candidate:
        return False
    try:
        ascii_host = candidate.encode("idna").decode("ascii")
    except UnicodeError:
        return False
    return bool(FQDN_REGEX.match(ascii_host))


def validate_host(v: str, port_mode: PortMode = "optional") -> bool:
    """Match ``v5_7.MiscUtils.validate_host`` host/port validation rules."""
    allow_wildcard = port_mode in ("optional", "required")
    if v.startswith("["):
        if v.endswith("]"):
            if port_mode == "required":
                return False
            host = v[1:-1]
        elif "]:" in v:
            if port_mode == "none":
                return False
            host, port_str = v[1:].rsplit("]:", 1)
            if not _is_valid_port(port_str):
                return False
        else:
            return False
        try:
            ipaddress.IPv6Address(host)
            return True
        except ValueError:
            return False

    if ":" in v:
        if port_mode in ("none", "optional", "optional_no_wildcard"):
            try:
                ipaddress.IPv6Address(v)
                return True
            except ValueError:
                if port_mode == "none":
                    return False
        host, port_str = v.rsplit(":", 1)
        if not _is_valid_port(port_str):
            return False
        return _is_valid_address(host, allow_wildcard=allow_wildcard)

    if port_mode == "required":
        return _is_valid_port(v)
    if port_mode in ("optional", "optional_no_wildcard"):
        if v == "" or _is_valid_port(v):
            return True
    return _is_valid_address(v, allow_wildcard=allow_wildcard)


# ---------------------------------------------------------------------------
# Output models (.output)
# ---------------------------------------------------------------------------


class OutputNMS(BaseModel, extra="forbid"):
    url: str
    username: str = ""
    password: str = ""
    instancegroup: str = ""
    synctime: Optional[int] = 0
    modules: Optional[List[str]] = Field(default_factory=list)

    @model_validator(mode="after")
    def check_type(self) -> "OutputNMS":
        try:
            TypeAdapter(HttpUrl).validate_python(self.url)
        except ValidationError as exc:
            raise ValueError(f"Malformed URL [{self.url}]") from exc
        return self


class OutputNGINXOne(BaseModel, extra="forbid"):
    url: str
    namespace: str = ""
    token: str = ""
    configsyncgroup: str = ""
    synctime: Optional[int] = 0
    modules: Optional[List[str]] = Field(default_factory=list)

    @model_validator(mode="after")
    def check_type(self) -> "OutputNGINXOne":
        try:
            TypeAdapter(HttpUrl).validate_python(self.url)
        except ValidationError as exc:
            raise ValueError(f"Malformed URL [{self.url}]") from exc
        return self


class License(BaseModel, extra="forbid"):
    endpoint: Optional[str] = "product.connect.nginx.com"
    token: Optional[str] = ""
    ssl_verify: bool = True
    grace_period: bool = False
    proxy: Optional[str] = ""
    proxy_username: Optional[str] = ""
    proxy_password: Optional[str] = ""


class Output(BaseModel, extra="forbid"):
    type: str
    synchronous: bool = True
    license: Optional[License] = None
    nms: Optional[OutputNMS] = None
    nginxone: Optional[OutputNGINXOne] = None

    @model_validator(mode="after")
    def check_type(self) -> "Output":
        valid = ["nms", "nginxone"]
        if self.type not in valid:
            raise ValueError(f"Invalid output type [{self.type}] must be one of {valid}")
        if self.type == "nms" and not self.nms:
            raise ValueError("Invalid output data for type [nms]")
        if self.type == "nginxone" and not self.nginxone:
            raise ValueError("Invalid output data for type [nginxone]")
        return self


# ---------------------------------------------------------------------------
# Shared & Profile models (.declaration)
# ---------------------------------------------------------------------------


class LocationAuthClient(BaseModel, extra="forbid"):
    profile: Optional[str] = ""


class LocationAuthServer(BaseModel, extra="forbid"):
    profile: Optional[str] = ""


class LocationAuth(BaseModel, extra="forbid"):
    client: Optional[List[LocationAuthClient]] = Field(default_factory=list)
    server: Optional[List[LocationAuthServer]] = Field(default_factory=list)


class AuthorizationProfileReference(BaseModel, extra="forbid"):
    profile: Optional[str] = ""


class ObjectFromSourceOfTruth(BaseModel, extra="forbid"):
    content: str = ""
    authentication: Optional[List[LocationAuthServer]] = Field(default_factory=list)

    @model_validator(mode="after")
    def check_type(self) -> "ObjectFromSourceOfTruth":
        prefixes = ("http://", "https://")
        if self.content != "" and (
            not self.content.lower().startswith(prefixes) and not is_base64(self.content)
        ):
            raise ValueError(
                f"Invalid content [{self.content[:48]}] must be either an HTTP(S) URL or a base64-encoded string"
            )
        return self


class TLSCertificate(BaseModel, extra="forbid"):
    type: str
    name: str
    contents: Optional[ObjectFromSourceOfTruth] = None

    @model_validator(mode="after")
    def check_type(self) -> "TLSCertificate":
        valid = ["certificate", "key"]
        if self.type not in valid:
            raise ValueError(f"Invalid certificate type [{self.type}] must be one of {valid}")
        return self


class NGINXPolicyVersion(BaseModel, extra="forbid"):
    tag: str = ""
    displayName: Optional[str] = ""
    description: Optional[str] = ""
    contents: Optional[ObjectFromSourceOfTruth] = None


class NGINXPolicy(BaseModel, extra="forbid"):
    type: str = "app_protect"
    name: str = ""
    active_tag: str = ""
    versions: Optional[List[NGINXPolicyVersion]] = Field(default_factory=list)

    @model_validator(mode="after")
    def check_type(self) -> "NGINXPolicy":
        valid = ["app_protect"]
        if self.type not in valid:
            raise ValueError(f"Invalid policy type [{self.type}] must be one of {valid}")
        return self


class AppProtectLogProfile(BaseModel, extra="forbid"):
    name: str
    format: Optional[str] = "default"
    format_string: Optional[str] = ""
    type: Optional[str] = "blocked"
    max_request_size: Optional[str] = "any"
    max_message_size: Optional[str] = "5k"
    escaping_characters_from: Optional[str] = ""
    escaping_characters_to: Optional[str] = ""
    list_prefix: Optional[str] = ""
    list_delimiter: Optional[str] = ","
    list_suffix: Optional[str] = ""

    @model_validator(mode="after")
    def check_type(self) -> "AppProtectLogProfile":
        valid_types = ["all", "illegal", "blocked"]
        if self.type not in valid_types:
            raise ValueError(f"Invalid WAF log type [{self.type}] must be one of {valid_types}")
        valid_formats = ["default", "grpc", "arcsight", "splunk", "user-defined"]
        if self.format not in valid_formats:
            raise ValueError(f"Invalid WAF log format [{self.format}] must be one of {valid_formats}")
        if self.format == "user-defined" and not self.format_string:
            raise ValueError("WAF log format user-defined requires format_string")
        return self


class LogProfile(BaseModel, extra="forbid"):
    type: str = "app_protect"
    app_protect: Optional[AppProtectLogProfile] = None

    @model_validator(mode="after")
    def check_type(self) -> "LogProfile":
        if self.type != "app_protect" or self.app_protect is None:
            raise ValueError(f"Invalid log profile data for type [{self.type}]")
        return self


class OcspStapling(BaseModel, extra="forbid"):
    enabled: Optional[bool] = False
    verify: Optional[bool] = False
    responder: Optional[str] = ""


class Ocsp(BaseModel, extra="forbid"):
    enabled: Optional[str] = "off"
    responder: Optional[str] = ""

    @model_validator(mode="after")
    def check_type(self) -> "Ocsp":
        valid = ["on", "off", "leaf"]
        if self.enabled not in valid:
            raise ValueError(f"Invalid OCSP validation type [{self.enabled}] must be one of {valid}")
        return self


class AuthClientMtls(BaseModel, extra="forbid"):
    enabled: Optional[str] = "off"
    client_certificates: str = ""
    trusted_ca_certificates: Optional[str] = ""
    ocsp: Optional[Ocsp] = None
    stapling: Optional[OcspStapling] = None

    @model_validator(mode="after")
    def check_type(self) -> "AuthClientMtls":
        valid = ["on", "off", "optional", "optional_no_ca"]
        if self.enabled not in valid:
            raise ValueError(f"Invalid mTLS type [{self.enabled}] must be one of {valid}")
        return self


class AuthClientJWT(BaseModel, extra="forbid"):
    realm: str = "JWT Authentication"
    key: str = ""
    cachetime: Optional[int] = 0
    jwt_type: str = "signed"
    token_location: Optional[str] = ""

    @model_validator(mode="after")
    def check_type(self) -> "AuthClientJWT":
        valid = ["signed", "encrypted", "nested"]
        if self.jwt_type not in valid:
            raise ValueError(f"Invalid JWT type [{self.jwt_type}] must be one of {valid}")
        return self


class AuthClientOIDC(BaseModel, extra="forbid"):
    issuer: str = ""
    client_id: str = ""
    client_secret: str = ""
    config_url: Optional[str] = ""
    cookie_name: Optional[str] = ""
    extra_auth_args: Optional[str] = ""
    redirect_uri: Optional[str] = "/oidc_callback"
    logout_uri: Optional[str] = ""
    post_logout_uri: Optional[str] = ""
    logout_token_hint: Optional[bool] = False
    scope: Optional[str] = "openid"
    session_store: Optional[str] = ""
    session_sync_leeway: Optional[str] = "0"
    session_timeout: Optional[str] = "8h"
    ssl_crl: Optional[str] = ""
    ssl_trusted_certificate: Optional[str] = ""
    userinfo: Optional[bool] = False

    @model_validator(mode="after")
    def check_type(self) -> "AuthClientOIDC":
        if self.issuer:
            try:
                TypeAdapter(HttpUrl).validate_python(self.issuer)
            except ValidationError as exc:
                raise ValueError(f"Malformed issuer URL [{self.issuer}]") from exc
        if self.config_url:
            try:
                TypeAdapter(HttpUrl).validate_python(self.config_url)
            except ValidationError as exc:
                raise ValueError(f"Malformed config URL [{self.config_url}]") from exc
        if self.redirect_uri and not self.redirect_uri.startswith("/"):
            raise ValueError(f"Invalid redirect URI [{self.redirect_uri}]")
        if self.logout_uri and not self.logout_uri.startswith("/"):
            raise ValueError(f"Invalid logout URI [{self.logout_uri}]")
        if self.post_logout_uri and not self.post_logout_uri.startswith("/"):
            raise ValueError(f"Invalid post logout URI [{self.post_logout_uri}]")
        return self


class AuthServerToken(BaseModel, extra="forbid"):
    token: str = ""
    type: Optional[str] = ""
    location: Optional[str] = ""
    username: Optional[str] = ""
    password: Optional[str] = ""

    @model_validator(mode="after")
    def check_type(self) -> "AuthServerToken":
        tokentype = (self.type or "").lower()
        valid = ["bearer", "header", "basic", ""]
        if tokentype not in valid:
            raise ValueError(f"Invalid token type [{tokentype}] must be one of {valid}")
        if tokentype == "header" and not self.location:
            raise ValueError("Empty location for [header] token")
        if tokentype == "basic" and (not self.username or not self.password):
            raise ValueError("Missing username/password for [basic] token")
        return self


class AuthServerMtls(BaseModel, extra="forbid"):
    certificate: str = ""
    key: str = ""


class Authentication_Client(BaseModel, extra="forbid"):
    name: str
    type: str
    jwt: Optional[AuthClientJWT] = None
    mtls: Optional[AuthClientMtls] = None
    oidc: Optional[AuthClientOIDC] = None

    @model_validator(mode="after")
    def check_type(self) -> "Authentication_Client":
        valid = ["jwt", "mtls", "oidc"]
        if self.type not in valid:
            raise ValueError(f"Invalid client authentication type [{self.type}] must be one of {valid}")
        if not re.search(ALPHANUM_REGEXP, self.name):
            raise ValueError(f"Invalid name [{self.name}] should match regexp {ALPHANUM_REGEXP}")
        return self


class Authentication_Server(BaseModel, extra="forbid"):
    name: str
    type: str
    token: Optional[AuthServerToken] = None
    mtls: Optional[AuthServerMtls] = None

    @model_validator(mode="after")
    def check_type(self) -> "Authentication_Server":
        valid = ["token", "mtls"]
        if self.type not in valid:
            raise ValueError(f"Invalid server authentication type [{self.type}] must be one of {valid}")
        if not re.search(ALPHANUM_REGEXP, self.name):
            raise ValueError(f"Invalid name [{self.name}] should match regexp {ALPHANUM_REGEXP}")
        return self


class Authentication(BaseModel, extra="forbid"):
    client: Optional[List[Authentication_Client]] = Field(default_factory=list)
    server: Optional[List[Authentication_Server]] = Field(default_factory=list)


class JwtAuthZNameValue(BaseModel, extra="forbid"):
    name: str
    value: List[str]
    errorcode: Optional[int] = 401

    @model_validator(mode="after")
    def check_type(self) -> "JwtAuthZNameValue":
        if self.errorcode not in [401, 403]:
            raise ValueError(f"Invalid errorcode [{self.errorcode}] must be 401 or 403")
        return self


class AuthorizationJWT(BaseModel, extra="forbid"):
    claims: List[JwtAuthZNameValue]


class Authorization(BaseModel, extra="forbid"):
    name: str
    type: str = "jwt"
    jwt: Optional[AuthorizationJWT] = None

    @model_validator(mode="after")
    def check_type(self) -> "Authorization":
        if self.type != "jwt":
            raise ValueError(f"Invalid authorization type [{self.type}] must be ['jwt']")
        if not re.search(ALPHANUM_REGEXP, self.name):
            raise ValueError(f"Invalid name [{self.name}] should match regexp {ALPHANUM_REGEXP}")
        return self


class Resolver(BaseModel, extra="forbid"):
    name: str
    address: str
    valid: Optional[str] = ""
    ipv4: bool = True
    ipv6: bool = True
    timeout: str = "30s"

    @model_validator(mode="after")
    def check_type(self) -> "Resolver":
        if not re.search(ALPHANUM_REGEXP, self.name):
            raise ValueError(f"Invalid resolver name [{self.name}] should match regexp {ALPHANUM_REGEXP}")
        if not validate_host(v=self.address, port_mode="optional_no_wildcard"):
            raise ValueError(f"Invalid address [{self.address}] should be a valid FQDN, IPv4, or IPv6 address")
        return self


class RateLimitItem(BaseModel, extra="forbid"):
    name: str
    key: str
    size: Optional[str] = ""
    rate: Optional[str] = ""

    @model_validator(mode="after")
    def check_type(self) -> "RateLimitItem":
        if not re.search(ALPHANUM_REGEXP, self.name):
            raise ValueError(f"Invalid name [{self.name}] should match regexp {ALPHANUM_REGEXP}")
        return self


class CacheProfile(BaseModel, extra="forbid"):
    name: str
    basepath: Optional[str] = "/tmp"
    size: Optional[str] = "10m"
    ttl: Optional[str] = "10m"
    max_size: Optional[str] = ""
    min_free: Optional[str] = ""

    @model_validator(mode="after")
    def check_type(self) -> "CacheProfile":
        if not re.search(ALPHANUM_REGEXP, self.name):
            raise ValueError(f"Invalid cache name [{self.name}] should match regexp {ALPHANUM_REGEXP}")
        return self


class CacheObjectTTL(BaseModel, extra="forbid"):
    code: str = "any"
    ttl: str = "10m"

    @model_validator(mode="after")
    def check_type(self) -> "CacheObjectTTL":
        code = self.code
        if (code.isdigit() and (int(code) < 100 or int(code) >= 600)) or (not code.isdigit() and code != "any"):
            raise ValueError(f"Invalid cache HTTP code [{code}] should be 100..599 or 'any'")
        return self


class CacheItem(BaseModel, extra="forbid"):
    profile: Optional[str] = ""
    key: Optional[str] = "$scheme$proxy_host$request_uri"
    validity: Optional[List[CacheObjectTTL]] = Field(default_factory=list)

    @model_validator(mode="after")
    def check_type(self) -> "CacheItem":
        if self.profile and not re.search(ALPHANUM_REGEXP, self.profile):
            raise ValueError(f"Invalid cache item [{self.profile}] should match regexp {ALPHANUM_REGEXP}")
        return self


class AcmeIssuers(BaseModel, extra="forbid"):
    name: str = ""
    uri: str = ""
    account_key: Optional[str] = ""
    contact: Optional[str] = ""
    ssl_trusted_certificate: Optional[str] = ""
    ssl_verify: Optional[bool] = False
    state_path: Optional[str] = ""
    accept_terms_of_service: Optional[bool] = False


# ---------------------------------------------------------------------------
# HTTP, API Gateway, & Layer4 models
# ---------------------------------------------------------------------------


class Tls(BaseModel, extra="forbid"):
    certificate: Optional[str] = ""
    key: Optional[str] = ""
    acme_issuer: Optional[str] = ""
    ciphers: Optional[str] = ""
    protocols: Optional[List[str]] = Field(default_factory=list)
    authentication: Optional[LocationAuth] = None

    @model_validator(mode="after")
    def check_type(self) -> "Tls":
        if self.acme_issuer and (self.certificate or self.key):
            raise ValueError("Certificate and key not allowed when ACME is used")
        if not self.acme_issuer and (not self.certificate or not self.key):
            raise ValueError("Certificate and key required")
        return self


class L4Tls(BaseModel, extra="forbid"):
    certificate: str = ""
    key: str = ""
    ciphers: Optional[str] = ""
    protocols: Optional[List[str]] = Field(default_factory=list)
    authentication: Optional[LocationAuth] = None


class Listen(BaseModel, extra="forbid"):
    address: Optional[str] = ""
    http2: Optional[bool] = False
    tls: Optional[Tls] = None

    @model_validator(mode="after")
    def check_type(self) -> "Listen":
        addr = self.address or ""
        if not validate_host(v=addr, port_mode="optional"):
            raise ValueError(
                f"Invalid address [{addr}] should be a valid FQDN, IPv4, or IPv6 address, and optional port"
            )
        return self


class ListenL4(BaseModel, extra="forbid"):
    address: Optional[str] = ""
    protocol: Optional[str] = "tcp"
    tls: Optional[L4Tls] = None

    @model_validator(mode="after")
    def check_type(self) -> "ListenL4":
        if self.protocol not in ["tcp", "udp"]:
            raise ValueError(f"Invalid protocol [{self.protocol}] must be ['tcp', 'udp']")
        if self.protocol != "tcp" and self.tls and self.tls.certificate:
            raise ValueError("TLS termination over UDP is not supported")
        addr = self.address or ""
        if not validate_host(v=addr, port_mode="required"):
            raise ValueError(
                f"Invalid address [{addr}] should be a valid FQDN, IPv4, or IPv6 address, and port"
            )
        return self


class LogAccess(BaseModel, extra="forbid"):
    destination: str
    format: Optional[str] = "combined"
    condition: Optional[str] = ""


class LogError(BaseModel, extra="forbid"):
    destination: str
    level: Optional[str] = "info"

    @model_validator(mode="after")
    def check_type(self) -> "LogError":
        valid = ["debug", "info", "notice", "warn", "error", "crit", "alert", "emerg"]
        if self.level not in valid:
            raise ValueError(f"Invalid error log level [{self.level}] must be one of {valid}")
        return self


class Log(BaseModel, extra="forbid"):
    access: Optional[LogAccess] = None
    error: Optional[LogError] = None


class RateLimit(BaseModel, extra="forbid"):
    profile: Optional[str] = ""
    httpcode: Optional[int] = 429
    burst: Optional[int] = 0
    delay: Optional[int] = 0


class HTTPHeader(BaseModel, extra="forbid"):
    name: str = ""
    value: str = ""


class LocationHeaderToClient(BaseModel, extra="forbid"):
    add: Optional[List[HTTPHeader]] = Field(default_factory=list)
    delete: Optional[List[str]] = Field(default_factory=list)
    replace: Optional[List[HTTPHeader]] = Field(default_factory=list)


class LocationHeaderToServer(BaseModel, extra="forbid"):
    set: Optional[List[HTTPHeader]] = Field(default_factory=list)
    delete: Optional[List[str]] = Field(default_factory=list)


class LocationHeaders(BaseModel, extra="forbid"):
    to_server: Optional[LocationHeaderToServer] = None
    to_client: Optional[LocationHeaderToClient] = None


class HealthCheck(BaseModel, extra="forbid"):
    enabled: Optional[bool] = False
    uri: Optional[str] = "/"
    interval: Optional[int] = 5
    fails: Optional[int] = 1
    passes: Optional[int] = 1


class AppProtectLog(BaseModel, extra="forbid"):
    enabled: Optional[bool] = False
    profile_name: Optional[str] = ""
    destination: Optional[str] = ""


class AppProtect(BaseModel, extra="forbid"):
    enabled: Optional[bool] = False
    policy: str = ""
    log: Optional[AppProtectLog] = None


class RateLimitApiGw(BaseModel, extra="forbid"):
    profile: Optional[str] = ""
    httpcode: Optional[int] = 429
    burst: Optional[int] = 0
    delay: Optional[int] = 0
    enforceOnPaths: Optional[bool] = True
    paths: Optional[List[str]] = Field(default_factory=list)


class APIGatewayAuthentication(BaseModel, extra="forbid"):
    client: Optional[List[LocationAuthClient]] = Field(default_factory=list)
    enforceOnPaths: Optional[bool] = True
    paths: Optional[List[str]] = Field(default_factory=list)


class APIGatewayAuthorization(BaseModel, extra="forbid"):
    profile: str
    enforceOnPaths: Optional[bool] = True
    paths: Optional[List[str]] = Field(default_factory=list)


class APIGatewayCache(BaseModel, extra="forbid"):
    profile: str
    key: Optional[str] = "$scheme$proxy_host$request_uri"
    validity: Optional[List[CacheObjectTTL]] = Field(default_factory=list)
    enforceOnPaths: Optional[bool] = True
    paths: Optional[List[str]] = Field(default_factory=list)

    @model_validator(mode="after")
    def check_type(self) -> "APIGatewayCache":
        if not re.search(ALPHANUM_REGEXP, self.profile):
            raise ValueError(f"Invalid cache item [{self.profile}] should match regexp {ALPHANUM_REGEXP}")
        return self


class API_Gateway(BaseModel, extra="forbid"):
    enabled: Optional[bool] = False
    strip_uri: Optional[bool] = False
    server_url: Optional[str] = ""
    enforce_methods: Optional[bool] = True
    enforce_bodies: Optional[bool] = True
    enforce_parameters: Optional[bool] = True
    enforce_response_codes: Optional[bool] = True

    @model_validator(mode="after")
    def check_type(self) -> "API_Gateway":
        if self.server_url:
            try:
                TypeAdapter(HttpUrl).validate_python(self.server_url)
            except ValidationError as exc:
                raise ValueError(f"Malformed URL [{self.server_url}]") from exc
        return self


class DevPortal_Redocly(BaseModel, extra="forbid"):
    uri: Optional[str] = "/devportal.html"

    @model_validator(mode="after")
    def check_type(self) -> "DevPortal_Redocly":
        if self.uri and not self.uri.startswith("/"):
            raise ValueError(f"Invalid developer portal URI [{self.uri}]")
        return self


class DevPortal_Backstage(BaseModel, extra="forbid"):
    name: str = ""
    lifecycle: Optional[str] = "production"
    owner: str = ""
    system: Optional[str] = ""

    @model_validator(mode="after")
    def check_type(self) -> "DevPortal_Backstage":
        valid = ["experimental", "production", "deprecated"]
        if self.lifecycle not in valid:
            raise ValueError(f"Invalid developer portal lifecycle [{self.lifecycle}] must be one of {valid}")
        return self


class DevPortal_Readme(BaseModel, extra="forbid"):
    api_key: str = ""
    branch: Optional[str] = ""
    unique_id: str = ""


class DeveloperPortal(BaseModel, extra="forbid"):
    enabled: Optional[bool] = False
    type: str = ""
    redocly: Optional[DevPortal_Redocly] = None
    backstage: Optional[DevPortal_Backstage] = None
    readme: Optional[DevPortal_Readme] = None

    @model_validator(mode="after")
    def check_type(self) -> "DeveloperPortal":
        valid = ["redocly", "backstage", "readme"]
        if self.enabled and self.type not in valid:
            raise ValueError(f"Invalid developer portal type [{self.type}] must be one of {valid}")
        if self.type == "redocly" and not self.redocly:
            raise ValueError("Missing developer portal data for type [redocly]")
        if self.type == "backstage" and not self.backstage:
            raise ValueError("Missing developer portal data for type [backstage]")
        if self.type == "readme" and not self.readme:
            raise ValueError("Missing developer portal data for type [readme]")
        return self


class Visibility_Moesif(BaseModel, extra="forbid"):
    application_id: str = ""
    plugin_path: Optional[str] = "/usr/local/share/lua/5.1/resty/moesif"


class Visibility(BaseModel, extra="forbid"):
    enabled: Optional[bool] = False
    type: str = ""
    moesif: Optional[Visibility_Moesif] = None

    @model_validator(mode="after")
    def check_type(self) -> "Visibility":
        if self.enabled and self.type != "moesif":
            raise ValueError(f"Invalid visibility type [{self.type}] must be ['moesif']")
        if self.type == "moesif" and not self.moesif:
            raise ValueError("Missing visibility data for type [moesif]")
        return self


class APIGateway(BaseModel, extra="forbid"):
    openapi_schema: Optional[ObjectFromSourceOfTruth] = None
    api_gateway: Optional[API_Gateway] = None
    developer_portal: Optional[DeveloperPortal] = None
    visibility: Optional[List[Visibility]] = Field(default_factory=list)
    rate_limit: Optional[List[RateLimitApiGw]] = Field(default_factory=list)
    authentication: Optional[APIGatewayAuthentication] = None
    authorization: Optional[List[APIGatewayAuthorization]] = Field(default_factory=list)
    cache: Optional[List[APIGatewayCache]] = Field(default_factory=list)
    log: Optional[Log] = None


class NjsHook_js_body_filter(BaseModel, extra="forbid"):
    buffer_type: Optional[str] = ""


class NjsHook_js_periodic(BaseModel, extra="forbid"):
    interval: Optional[str] = ""
    jitter: Optional[int] = 0
    worker_affinity: Optional[str] = ""


class NjsHook_js_preload_object(BaseModel, extra="forbid"):
    file: str


class NjsHook_js_set(BaseModel, extra="forbid"):
    variable: str


class NjsHookHttpServerDetails(BaseModel, extra="forbid"):
    type: str
    js_preload_object: Optional[NjsHook_js_preload_object] = None
    js_set: Optional[NjsHook_js_set] = None

    @model_validator(mode="after")
    def check_type(self) -> "NjsHookHttpServerDetails":
        valid = ["js_preload_object", "js_set"]
        if self.type not in valid:
            raise ValueError(f"Invalid hook [{self.type}] must be one of {valid}")
        return self


class NjsHookLocationDetails(BaseModel, extra="forbid"):
    type: str
    js_preload_object: Optional[NjsHook_js_preload_object] = None
    js_set: Optional[NjsHook_js_set] = None
    js_body_filter: Optional[NjsHook_js_body_filter] = None
    js_periodic: Optional[NjsHook_js_periodic] = None

    @model_validator(mode="after")
    def check_type(self) -> "NjsHookLocationDetails":
        valid = ["js_body_filter", "js_content", "js_header_filter", "js_periodic", "js_preload_object", "js_set"]
        if self.type not in valid:
            raise ValueError(f"Invalid hook [{self.type}] must be one of {valid}")
        return self


class NjsHookHttpServer(BaseModel, extra="forbid"):
    hook: NjsHookHttpServerDetails
    profile: str
    function: str


class NjsHookLocation(BaseModel, extra="forbid"):
    hook: NjsHookLocationDetails
    profile: str
    function: str


class NjsFile(BaseModel, extra="forbid"):
    name: str
    file: ObjectFromSourceOfTruth

    @model_validator(mode="after")
    def check_type(self) -> "NjsFile":
        if not re.search(ALPHANUM_REGEXP, self.name):
            raise ValueError(f"Invalid name [{self.name}] should match regexp {ALPHANUM_REGEXP}")
        return self


class Location(BaseModel, extra="forbid"):
    uri: str
    urimatch: Optional[str] = "prefix"
    upstream: Optional[str] = ""
    log: Optional[Log] = None
    apigateway: Optional[APIGateway] = None
    caching: Optional[str] = ""
    rate_limit: Optional[RateLimit] = None
    health_check: Optional[HealthCheck] = None
    app_protect: Optional[AppProtect] = None
    snippet: Optional[ObjectFromSourceOfTruth] = None
    authentication: Optional[LocationAuth] = None
    authorization: Optional[AuthorizationProfileReference] = None
    headers: Optional[LocationHeaders] = None
    njs: Optional[List[NjsHookLocation]] = Field(default_factory=list)
    cache: Optional[CacheItem] = None

    @model_validator(mode="after")
    def check_type(self) -> "Location":
        valid = ["prefix", "exact", "regex", "iregex", "best"]
        if self.urimatch not in valid:
            raise ValueError(f"Invalid URI match type [{self.urimatch}] must be one of {valid}")
        if self.upstream and not self.upstream.lower().startswith(("http://", "https://")):
            raise ValueError("Upstream must start with 'http://' or 'https://'")
        return self


class Server(BaseModel, extra="forbid"):
    name: str
    names: Optional[List[str]] = Field(default_factory=list)
    resolver: Optional[str] = ""
    listen: Optional[Listen] = None
    log: Optional[Log] = None
    locations: Optional[List[Location]] = Field(default_factory=list)
    app_protect: Optional[AppProtect] = None
    snippet: Optional[ObjectFromSourceOfTruth] = None
    headers: Optional[LocationHeaders] = None
    njs: Optional[List[NjsHookHttpServer]] = Field(default_factory=list)
    authentication: Optional[LocationAuth] = None
    authorization: Optional[AuthorizationProfileReference] = None
    cache: Optional[CacheItem] = None

    @model_validator(mode="after")
    def check_type(self) -> "Server":
        if not re.search(ALPHANUM_REGEXP, self.name):
            raise ValueError(f"Invalid name [{self.name}] should match regexp {ALPHANUM_REGEXP}")
        return self


class Sticky(BaseModel, extra="forbid"):
    cookie: str = ""
    expires: Optional[str] = ""
    domain: Optional[str] = ""
    path: Optional[str] = ""


class Origin(BaseModel, extra="forbid"):
    server: str
    weight: Optional[int] = 1
    max_fails: Optional[int] = 1
    fail_timeout: Optional[str] = "10s"
    max_conns: Optional[int] = 0
    slow_start: Optional[str] = "0"
    backup: Optional[bool] = False


class L4Origin(BaseModel, extra="forbid"):
    server: str
    weight: Optional[int] = 1
    max_fails: Optional[int] = 1
    fail_timeout: Optional[str] = "10s"
    max_conns: Optional[int] = 0
    slow_start: Optional[str] = "0"
    backup: Optional[bool] = False


class Upstream(BaseModel, extra="forbid"):
    name: str
    resolver: Optional[str] = ""
    origin: Optional[List[Origin]] = Field(default_factory=list)
    sticky: Optional[Sticky] = None
    snippet: Optional[ObjectFromSourceOfTruth] = None

    @model_validator(mode="after")
    def check_type(self) -> "Upstream":
        if not re.search(ALPHANUM_REGEXP, self.name):
            raise ValueError(f"Invalid name [{self.name}] should match regexp {ALPHANUM_REGEXP}")
        return self


class L4Upstream(BaseModel, extra="forbid"):
    name: str
    resolver: Optional[str] = ""
    origin: Optional[List[L4Origin]] = Field(default_factory=list)
    snippet: Optional[ObjectFromSourceOfTruth] = None

    @model_validator(mode="after")
    def check_type(self) -> "L4Upstream":
        if not re.search(ALPHANUM_REGEXP, self.name):
            raise ValueError(f"Invalid name [{self.name}] should match regexp {ALPHANUM_REGEXP}")
        return self


class L4Server(BaseModel, extra="forbid"):
    name: str
    resolver: Optional[str] = ""
    listen: Optional[ListenL4] = None
    log: Optional[Log] = None
    upstream: Optional[str] = ""
    snippet: Optional[ObjectFromSourceOfTruth] = None

    @model_validator(mode="after")
    def check_type(self) -> "L4Server":
        if not re.search(ALPHANUM_REGEXP, self.name):
            raise ValueError(f"Invalid name [{self.name}] should match regexp {ALPHANUM_REGEXP}")
        return self


class HttpLogFormat(BaseModel, extra="forbid"):
    name: str
    escape: str = "default"
    format: str

    @model_validator(mode="after")
    def check_type(self) -> "HttpLogFormat":
        if self.escape not in ["default", "json", "none"]:
            raise ValueError(f"Invalid escape mode [{self.escape}]")
        return self


class L4LogFormat(BaseModel, extra="forbid"):
    name: str
    escape: str = "default"
    format: str

    @model_validator(mode="after")
    def check_type(self) -> "L4LogFormat":
        if self.escape not in ["default", "json", "none"]:
            raise ValueError(f"Invalid escape mode [{self.escape}]")
        return self


class NginxPlusApi(BaseModel, extra="forbid"):
    write: Optional[bool] = False
    listen: Optional[str] = ""
    allow_acl: Optional[str] = ""


class MapEntry(BaseModel, extra="forbid"):
    key: str
    keymatch: str
    value: str

    @model_validator(mode="after")
    def check_type(self) -> "MapEntry":
        if self.keymatch not in ["exact", "regex", "iregex"]:
            raise ValueError(f"Invalid key match type [{self.keymatch}]")
        return self


class Map(BaseModel, extra="forbid"):
    match: str
    variable: str
    entries: Optional[List[MapEntry]] = Field(default_factory=list)


class Layer4(BaseModel, extra="forbid"):
    servers: Optional[List[L4Server]] = Field(default_factory=list)
    upstreams: Optional[List[L4Upstream]] = Field(default_factory=list)
    authentication: Optional[Authentication] = None
    logformats: Optional[List[L4LogFormat]] = Field(default_factory=list)


class Http(BaseModel, extra="forbid"):
    servers: Optional[List[Server]] = Field(default_factory=list)
    upstreams: Optional[List[Upstream]] = Field(default_factory=list)
    caching: Optional[List[dict]] = Field(default_factory=list)
    rate_limit: Optional[List[RateLimitItem]] = Field(default_factory=list)
    nginx_plus_api: Optional[NginxPlusApi] = None
    maps: Optional[List[Map]] = Field(default_factory=list)
    snippet: Optional[ObjectFromSourceOfTruth] = None
    njs: Optional[List[NjsHookHttpServer]] = Field(default_factory=list)
    njs_profiles: Optional[List[NjsFile]] = Field(default_factory=list)
    cache: Optional[List[CacheProfile]] = Field(default_factory=list)
    logformats: Optional[List[HttpLogFormat]] = Field(default_factory=list)
    resolver: Optional[str] = ""
    acme_issuers: Optional[List[AcmeIssuers]] = Field(default_factory=list)
    policies: Optional[List[NGINXPolicy]] = Field(default_factory=list)
    log_profiles: Optional[List[LogProfile]] = Field(default_factory=list)


class Declaration(BaseModel, extra="forbid"):
    layer4: Optional[Layer4] = None
    http: Optional[Http] = None
    authentication: Optional[Authentication] = None
    authorization: Optional[List[Authorization]] = Field(default_factory=list)
    resolvers: Optional[List[Resolver]] = Field(default_factory=list)
    certificates: Optional[List[TLSCertificate]] = Field(default_factory=list)


class ConfigDeclaration(BaseModel, extra="forbid"):
    output: Output
    declaration: Optional[Declaration] = None


# ---------------------------------------------------------------------------
# Cross-reference validator (mirrors V5_7_ConfigBuilder & NIMNAPUtils)
# ---------------------------------------------------------------------------


def validate_declaration_semantics(declaration_dict: dict[str, Any]) -> list[str]:
    """Validate structural Pydantic rules AND profile cross-references on ``.declaration``."""
    errors: list[str] = []
    try:
        decl = Declaration.model_validate(declaration_dict)
    except ValidationError as exc:
        for err in exc.errors():
            loc = ".".join(str(x) for x in err["loc"])
            errors.append(f"{loc}: {err['msg']}")
        return errors

    resolvers = {r.name for r in (decl.resolvers or [])}
    auth_client = {a.name for a in ((decl.authentication.client if decl.authentication else None) or [])}
    auth_server = {a.name for a in ((decl.authentication.server if decl.authentication else None) or [])}
    authz = {a.name for a in (decl.authorization or [])}

    http = decl.http
    if http:
        http_upstreams = {u.name for u in (http.upstreams or [])}
        rate_limits = {r.name for r in (http.rate_limit or [])}
        caches = {c.name for c in (http.cache or [])}
        policies = {p.name for p in (http.policies or [])}
        njs_profiles = {p.name.replace(" ", "_") for p in (http.njs_profiles or [])}
        log_profiles = {
            lp.app_protect.name
            for lp in (http.log_profiles or [])
            if lp.app_protect and lp.app_protect.name
        }

        for njsp in http.njs_profiles or []:
            if njsp.file and njsp.file.authentication:
                for sref in njsp.file.authentication:
                    if sref.profile and sref.profile not in auth_server:
                        errors.append(
                            f"njs profile [{njsp.name}] references unknown server auth [{sref.profile}]"
                        )

        def _validate_njs_hook(nh: NjsHookHttpServer | NjsHookLocation, scope_label: str) -> None:
            if not nh.profile or nh.profile not in njs_profiles:
                errors.append(
                    f"{scope_label} njs hook references unknown njs profile [{nh.profile}] (available: {sorted(njs_profiles)})"
                )
            if not (nh.function or "").strip():
                errors.append(f"{scope_label} njs hook for profile [{nh.profile}] requires a function name")
            ht = nh.hook.type
            if ht == "js_set":
                if not nh.hook.js_set or not (nh.hook.js_set.variable or "").strip():
                    errors.append(f"{scope_label} njs js_set hook requires a target variable (e.g. $my_var)")
            elif ht == "js_preload_object":
                if nh.hook.js_preload_object is None:
                    errors.append(f"{scope_label} njs js_preload_object hook requires js_preload_object settings")
            elif isinstance(nh.hook, NjsHookLocationDetails):
                if ht == "js_body_filter" and nh.hook.js_body_filter is None:
                    errors.append(f"{scope_label} njs js_body_filter hook requires js_body_filter settings")
                elif ht == "js_periodic" and nh.hook.js_periodic is None:
                    errors.append(f"{scope_label} njs js_periodic hook requires js_periodic settings")

        for nh in http.njs or []:
            _validate_njs_hook(nh, "HTTP")

        if http.resolver and http.resolver not in resolvers:
            errors.append(f"HTTP resolver [{http.resolver}] not defined in .declaration.resolvers")

        for u in http.upstreams or []:
            if u.resolver and u.resolver not in resolvers:
                errors.append(f"HTTP upstream [{u.name}] references unknown resolver [{u.resolver}]")

        for p in http.policies or []:
            version_tags = {v.tag for v in (p.versions or []) if v.tag}
            if p.active_tag and p.active_tag not in version_tags:
                errors.append(f"WAF policy [{p.name}] active_tag [{p.active_tag}] not found in versions")

        for srv in http.servers or []:
            if srv.resolver and srv.resolver not in resolvers:
                errors.append(f"Server [{srv.name}] references unknown resolver [{srv.resolver}]")
            if srv.app_protect and srv.app_protect.enabled:
                if srv.app_protect.policy not in policies:
                    errors.append(f"Server [{srv.name}] references unknown WAF policy [{srv.app_protect.policy}]")
                if (
                    srv.app_protect.log
                    and srv.app_protect.log.enabled
                    and srv.app_protect.log.profile_name
                    and srv.app_protect.log.profile_name not in log_profiles
                ):
                    errors.append(
                        f"Server [{srv.name}] references unknown WAF log profile [{srv.app_protect.log.profile_name}]"
                    )
            if srv.authentication and srv.authentication.client:
                for ref in srv.authentication.client:
                    if ref.profile and ref.profile not in auth_client:
                        errors.append(f"Server [{srv.name}] references unknown client auth [{ref.profile}]")
            if srv.authorization and srv.authorization.profile and srv.authorization.profile not in authz:
                errors.append(f"Server [{srv.name}] references unknown authorization [{srv.authorization.profile}]")
            for nh in srv.njs or []:
                _validate_njs_hook(nh, f"Server [{srv.name}]")

            for loc in srv.locations or []:
                for nh in loc.njs or []:
                    _validate_njs_hook(nh, f"Location [{loc.uri}]")
                if loc.upstream:
                    netloc = urlparse(loc.upstream).netloc
                    if netloc not in http_upstreams:
                        errors.append(
                            f"Location [{loc.uri}] upstream [{loc.upstream}] does not match any HTTP upstream {sorted(http_upstreams)}"
                        )
                if loc.rate_limit and loc.rate_limit.profile and loc.rate_limit.profile not in rate_limits:
                    errors.append(f"Location [{loc.uri}] references unknown rate_limit [{loc.rate_limit.profile}]")
                if loc.cache and loc.cache.profile and loc.cache.profile not in caches:
                    errors.append(f"Location [{loc.uri}] references unknown cache [{loc.cache.profile}]")
                if loc.app_protect and loc.app_protect.enabled and loc.app_protect.policy not in policies:
                    errors.append(f"Location [{loc.uri}] references unknown WAF policy [{loc.app_protect.policy}]")
                if loc.authentication:
                    for ref in loc.authentication.client or []:
                        if ref.profile and ref.profile not in auth_client:
                            errors.append(f"Location [{loc.uri}] references unknown client auth [{ref.profile}]")
                    for ref in loc.authentication.server or []:
                        if ref.profile and ref.profile not in auth_server:
                            errors.append(f"Location [{loc.uri}] references unknown server auth [{ref.profile}]")
                if loc.authorization and loc.authorization.profile and loc.authorization.profile not in authz:
                    errors.append(f"Location [{loc.uri}] references unknown authorization [{loc.authorization.profile}]")

                if loc.apigateway:
                    agw = loc.apigateway
                    if agw.authentication and agw.authentication.client:
                        for ref in agw.authentication.client:
                            if ref.profile and ref.profile not in auth_client:
                                errors.append(f"API Gateway [{loc.uri}] references unknown client auth [{ref.profile}]")
                    for az in agw.authorization or []:
                        if az.profile and az.profile not in authz:
                            errors.append(f"API Gateway [{loc.uri}] references unknown authorization [{az.profile}]")
                    for rl in agw.rate_limit or []:
                        if rl.profile and rl.profile not in rate_limits:
                            errors.append(f"API Gateway [{loc.uri}] references unknown rate_limit [{rl.profile}]")
                    for ca in agw.cache or []:
                        if ca.profile and ca.profile not in caches:
                            errors.append(f"API Gateway [{loc.uri}] references unknown cache [{ca.profile}]")
                    if agw.openapi_schema and agw.openapi_schema.authentication:
                        for sref in agw.openapi_schema.authentication:
                            if sref.profile and sref.profile not in auth_server:
                                errors.append(
                                    f"API Gateway [{loc.uri}] OpenAPI schema references unknown server auth [{sref.profile}]"
                                )

    layer4 = decl.layer4
    if layer4:
        l4_upstreams: set[str] = set()
        for u in layer4.upstreams or []:
            if u.name in l4_upstreams:
                errors.append(f"Duplicate Stream upstream pool name '{u.name}'")
            l4_upstreams.add(u.name)
            if u.resolver and u.resolver not in resolvers:
                errors.append(f"Stream upstream '{u.name}' references unknown DNS resolver '{u.resolver}'")
        seen_l4_servers: set[str] = set()
        for s in layer4.servers or []:
            if s.name in seen_l4_servers:
                errors.append(f"Duplicate Stream server name '{s.name}'; each listener must have a unique name")
            seen_l4_servers.add(s.name)
            if s.resolver and s.resolver not in resolvers:
                errors.append(f"Stream server '{s.name}' references unknown DNS resolver '{s.resolver}'")
            if not s.upstream and not s.snippet:
                errors.append(f"Stream server '{s.name}' must select a Target Stream Upstream")
            elif s.upstream and s.upstream not in l4_upstreams:
                avail = ", ".join(sorted(l4_upstreams)) if l4_upstreams else "none defined"
                errors.append(
                    f"Stream server '{s.name}' targets upstream '{s.upstream}', which does not exist (available: {avail})"
                )

    return errors
