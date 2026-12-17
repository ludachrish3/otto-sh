int f(int x)
{
  if (x > 2)
    return x * 2;
  return 1;
}

int main(int argc, char **argv)
{
  (void)argv;
  return f(argc + 2) > 0 ? 0 : 1;
}
