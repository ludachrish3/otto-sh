/* The trivial module of the attribution runs: it loads and unloads, and does nothing else. */
#include <linux/module.h>
#include <linux/kernel.h>
#include <linux/init.h>
MODULE_LICENSE("GPL");
static int __init hello_init(void) { printk(KERN_INFO "HELLO_INIT kmodcov attribution\n"); return 0; }
static void __exit hello_exit(void) { printk(KERN_INFO "HELLO_EXIT kmodcov attribution\n"); }
module_init(hello_init);
module_exit(hello_exit);
