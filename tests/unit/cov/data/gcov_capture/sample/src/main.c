#include "shared.h"

int util_a(int v);
int util_b(int v);
int other(int v);

static int classify(int a, int b)
{
    if (a > 1 && b < 5)
        return 1;
    return 0;
}

int never_called(int x)
{
    return x > 0 ? x * 2 : x - 1;
}

int main(void)
{
    int i;
    int total = 0;
    for (i = 0; i < 4; i++) {
        total += classify(i, i * 2);
        total += clamp(i, 1, 2);
    }
    total += util_a(1);
    total += util_b(0);
    total += other(3);
    return total > 1000 ? 1 : 0;
}
