#ifndef SHARED_H
#define SHARED_H

static inline int clamp(int v, int lo, int hi)
{
    if (v < lo)
        return lo;
    return v > hi ? hi : v;
}

#endif
