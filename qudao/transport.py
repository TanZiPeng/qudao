"""Portal-only HTTPS transport: pin a validated address, never follow redirects."""

import http.client
import ipaddress
import json
import socket
import ssl
import threading
from urllib.parse import urlsplit


class LimitedStream:
    def __init__(self, response, limit):
        self.response = response
        self.remaining = limit

    def account(self, data):
        self.remaining -= len(data)
        if self.remaining < 0:
            raise ValueError("响应过大")
        return data

    def read1(self, size):
        return self.account(self.response.read1(min(size, self.remaining + 1)))

    def __iter__(self):
        while line := self.response.readline(self.remaining + 1):
            yield self.account(line)


def post(url, headers, payload, *, consume=None):
    return request("POST", url, {"Content-Type": "application/json", **headers},
                   json.dumps(payload).encode(), consume)


def get(url, headers):
    return request("GET", url, {"Accept": "application/json", **headers}, None, None)


def request(method, url, headers, body, consume):
    parsed = urlsplit(url)
    host = parsed.hostname
    if (parsed.scheme != "https" or not host or parsed.port not in (None, 443)
            or parsed.username is not None or parsed.fragment or "\\" in url):
        raise ValueError("仅支持 HTTPS 443")
    addresses = socket.getaddrinfo(host, 443, socket.AF_INET, socket.SOCK_STREAM)
    for address in addresses:
        target = ipaddress.ip_address(address[4][0])
        if not target.is_global or target.is_multicast:
            raise ValueError("禁止访问非公网地址")
    connection = http.client.HTTPSConnection(host, timeout=12)
    with socket.create_connection(addresses[0][4], timeout=8) as raw:
        with ssl.create_default_context().wrap_socket(raw, server_hostname=host) as stream:
            connection.sock = stream
            deadline = threading.Timer(15 if method == "GET" else 60, interrupt, (stream,))
            deadline.start()
            try:
                path = parsed.path or "/"
                if parsed.query:
                    path += "?" + parsed.query
                connection.request(method, path, body, headers)
                with connection.getresponse() as response:
                    limit = 12582912 if path.endswith("/images/generations") else 1048576
                    metadata = {key.lower(): value for key, value in response.getheaders()}
                    if consume:
                        return consume(response.status, metadata, LimitedStream(response, limit))
                    body = response.read(limit + 1)
                    if len(body) > limit:
                        raise ValueError("响应过大")
                    return response.status, metadata, body
            finally:
                deadline.cancel()
                connection.close()


def interrupt(stream):
    try:
        stream.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass
