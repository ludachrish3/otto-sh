#include <stdexcept>

template <typename T>
T largest(T a, T b)
{
    if (a > b)
        return a;
    return b;
}

struct Shape {
    virtual ~Shape() {}
    virtual int sides() const { return 0; }
};

struct Square : Shape {
    ~Square() {}
    int sides() const { return 4; }
};

static int checked(int v)
{
    if (v < 0)
        throw std::runtime_error("negative");
    return v;
}

int main()
{
    Shape *s = new Square;
    int total = s->sides();
    delete s;
    total += largest(1, 2);
    total += static_cast<int>(largest(1.5, 0.5));
    try {
        total += checked(-1);
    } catch (const std::runtime_error &) {
        total += checked(1);
    }
    return total > 1000 ? 1 : 0;
}
