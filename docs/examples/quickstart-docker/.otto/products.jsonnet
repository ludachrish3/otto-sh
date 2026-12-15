// The docker track's products. The track page includes the definitions between
// `// doc: begin <id>` and `// doc: end <id>`.

// doc: begin compose-products
// wordcount and shout are installed into the compose container. A container
// host has no default staging directory, so stage_dir is absolute. A tool with
// something to stop stops it in uninstall; these are only files, so uninstall
// removes the file and leaves cov_dir. otto run cleanup removes the staged file
// either way, and cov_dir.
local tools = [
  {
    name: 'wordcount',
    kind: 'shell',
    artifact: 'build/src/wordcount/wordcount',
    stage_dir: '/opt/quickstart',
    check: 'test -x /opt/quickstart/wordcount',
    uninstall: 'rm -f /opt/quickstart/wordcount',
    match: { id: 'docker-host\\.quickstart\\.tools' },
  },
  {
    name: 'shout',
    kind: 'shell',
    artifact: 'build/src/shout/shout',
    stage_dir: '/opt/quickstart',
    check: 'test -x /opt/quickstart/shout',
    uninstall: 'rm -f /opt/quickstart/shout',
    match: { id: 'docker-host\\.quickstart\\.tools' },
  },
];
// doc: end compose-products

// doc: begin image-product
// banner is the image itself, run on the parent with `docker run -d`. Its
// cov_dir is bind-mounted at the same path, so its counters land on the parent;
// otto sets GCOV_PREFIX and GCOV_PREFIX_STRIP on that `docker run` itself.
local banner = {
  name: 'banner',
  kind: 'docker_image',
  image: 'quickstart-banner:latest',
  container_name: 'quickstart-banner',
  instrumented: true,
  cov_dir: '/tmp/quickstart-docker/banner',
  match: { id: 'docker-host' },
};
// doc: end image-product

// doc: begin product-list
// The project's product list: the tools, then the image.
tools + [banner]
// doc: end product-list
