/* The agent: the program under test, installed into the api container.
 * Built with coverage on, it writes its counters when it exits. */
#include <stdio.h>

int main(void) {
    puts("agent: ok");
    return 0;
}
