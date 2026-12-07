One lab, one element, one host:

```json
{
    "labs": {"bench": {}},
    "elements": [
        {
            "name": "devbox",
            "labs": ["bench"],
            "hosts": [
                {
                    "ip": "10.0.0.5",
                    "os_type": "unix",
                    "creds": [{"login": "dev", "password": "secret"}]
                }
            ]
        }
    ]
}
```
