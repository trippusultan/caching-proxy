**[Project URL](https://roadmap.sh/projects/caching-server)**

# Caching Proxy

A transparent HTTP caching proxy — cache responses from any upstream server and
serve them on subsequent identical requests.

## Features

- `X-Cache: HIT` / `X-Cache: MISS` response header
- File-backed cache (JSON) in `~/.cache/caching-proxy/cache.json`
- `--clear-cache` command to flush the store
- `--stats` command to inspect live cache entries
- Works with any HTTP upstream (use `http://httpbin.org` for local testing)

## Setup

```bash
cd /home/spoidy/workspace/caching-proxy
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

## Usage

```bash
# Start the proxy
caching-proxy start --port 3000 --origin http://httpbin.org

# Clear the cache
caching-proxy clear-cache

# Show cache statistics
caching-proxy stats
```

## Cache headers

| Header | Meaning |
|--------|---------|
| `X-Cache: HIT` | Response returned from local cache |
| `X-Cache: MISS` | Response fetched from the origin server |

## Internal cache management

- Cache DB: `~/.cache/caching-proxy/cache.json`
- Cache key: SHA-256(method + normalized URL)
- Default TTL: 60 s (overridden by upstream `Cache-Control: max-age=`)
- `POST`/`PUT`/`DELETE`/`PATCH` always bypass the cache (passthrough)
