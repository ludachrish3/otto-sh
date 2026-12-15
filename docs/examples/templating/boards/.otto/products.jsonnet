// The firmware, for every board, in three builds:
//   debug    the default run (--debug): an instrumented build, on every host
//   virtual  a --field run on a virtual board
//   sealed   a --field run on real hardware
local boards = import 'boards.libsonnet';

local builds = [
  { build: 'debug', variant: 'debug', match: {} },
  { build: 'virtual', variant: 'field', match: { is_virtual: true } },
  { build: 'sealed', variant: 'field', match: { is_virtual: false } },
];

// The images, most specific first: the first entry that matches a host wins.
// The line card in slot 1 runs the primary image; every other board runs
// its own board's image.
local images = [
  { image: 'lc-primary', board: 'lc', match: { board: 'lc', slot: 1 } },
  { image: 'lc', board: 'lc', match: { board: 'lc' } },
  { image: 'ctl', board: 'ctl', match: { board: 'ctl' } },
];

[
  {
    name: 'firmware',
    kind: 'shell',
    variant: b.variant,
    artifact: 'build/%s/%s-%s.bin' % [b.build, i.image, boards[i.board]],
    match: i.match + b.match,
  }
  for i in images
  for b in builds
]
