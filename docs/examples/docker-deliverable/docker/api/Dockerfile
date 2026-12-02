# The api image: a registry base image plus an SDK tarball from elsewhere in
# the project. vendor/sdk.tar.gz is not in this directory; context_files in
# .otto/settings.toml places it in the build context when otto stages it.
# ADD unpacks a local tarball into the destination directory.
FROM alpine:3.20
ADD vendor/sdk.tar.gz /opt/sdk/
CMD ["sleep", "infinity"]
