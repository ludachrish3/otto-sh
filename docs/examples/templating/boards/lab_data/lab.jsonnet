// A shelf of three boards, and the same shelf as virtual machines.
local shelf(lab, net, virtual) = {
  name: lab,
  labs: [lab],
  hosts: [
    { board: 'ctl', slot: 0, ip: net + '.10', is_virtual: virtual },
    { board: 'lc', slot: 1, ip: net + '.11', is_virtual: virtual },
    { board: 'lc', slot: 2, ip: net + '.12', is_virtual: virtual },
  ],
};

{
  labs: { shelf: {}, sim: {} },
  elements: [
    shelf('shelf', '10.30.1', false),
    shelf('sim', '10.30.2', true),
  ],
}
