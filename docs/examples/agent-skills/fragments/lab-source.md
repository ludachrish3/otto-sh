An entry with a `backend` declares a source in the project itself. Here it is
the built-in `json` backend reading the lab files committed beside the code,
which is what `otto init` scaffolds by default:

```toml
name = "my_project"
version = "1.0.0"

[[lab.sources]]
backend = "json"
paths = ["lab_data"]
```
