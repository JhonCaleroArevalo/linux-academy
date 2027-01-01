from ipaddress import ip_address
from urllib.parse import urlsplit

HTTP_BIND = "0.0.0.0"
HTTP_PORT = 8765


def listener_endpoint(settings, *, probe=False):
    mode = settings.get("ACADEMY_MODE", "proxy")
    if mode == "http":
        return ("127.0.0.1" if probe else HTTP_BIND), HTTP_PORT
    address = str(concrete_address(settings["ACADEMY_BIND"].strip('"')))
    origin = settings["ACADEMY_ORIGIN"].strip('"')
    return address, (urlsplit(origin).port or 443) if mode == "direct" else 8080


def direct_http_origin(host, destination):
    if destination:
        address, port = destination[:2]
        if host == f"{address}:{port}" or (address == "127.0.0.1" and host == f"localhost:{port}"):
            return f"http://{host}"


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

    if len(sys.argv) == 3 and sys.argv[1] == "--http-access":
        import json
        from pathlib import Path
        import subprocess

        interfaces = json.loads(subprocess.check_output(
            ["ip", "-j", "-4", "address", "show", "up", "scope", "global"], text=True,
        ))
        addresses = dict.fromkeys(
            address["local"] for interface in interfaces for address in interface.get("addr_info", [])
        )
        keyfile = Path(sys.argv[2])
        key = keyfile.read_text().strip() if keyfile.is_file() else ""
        print("\nPrivate first-run setup links" if key else "\nAcademy browser addresses")
        for address in (*addresses, "localhost"):
            suffix = f"#setup={key}" if key else ""
            print(f"http://{address}:{HTTP_PORT}/{suffix}")
        print()
    else:
        origin, bind, *proxy = sys.argv[1:]
        public_host(origin)
        print(origin, concrete_address(bind), *(concrete_address(value) for value in proxy))
