from ipaddress import ip_address
from urllib.parse import urlsplit


def public_host(origin):
    parsed = urlsplit(origin)
    if (
        parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
        or origin != f"https://{parsed.netloc}" or parsed.port in (0, 443)
        or parsed.netloc != parsed.netloc.lower()
        or any(not (char.isascii() and (char.isalnum() or char in ".-:[]")) for char in parsed.netloc)
    ):
        raise ValueError("Set a canonical HTTPS origin with no path or explicit default port.")
    return parsed.netloc


def concrete_address(value):
    address = ip_address(value)
    if address.is_unspecified or address.is_multicast or "%" in value:
        raise ValueError("Use a concrete unicast IP address.")
    return address


if __name__ == "__main__":
    import sys

    origin, bind, *proxy = sys.argv[1:]
    public_host(origin)
    print(origin, concrete_address(bind), *(concrete_address(value) for value in proxy))
