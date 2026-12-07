#!/bin/sh
# Build and run the gcov fixture sample: build.sh <sample-dir>; env CC required, CXX optional.
set -eu
sample=$(cd "$1" && pwd)
mkdir -p "$sample/build/obj/a" "$sample/build/obj/b"
cd "$sample/build"
"$CC" --coverage -O0 -std=gnu99 -c ../src/main.c -o obj/main.o
"$CC" --coverage -O0 -std=gnu99 -c ../src/a/util.c -o obj/a/util.o
"$CC" --coverage -O0 -std=gnu99 -c ../src/b/util.c -o obj/b/util.o
"$CC" --coverage -O0 -std=gnu99 -c "$sample/src/other.c" -o obj/other.o
"$CC" --coverage obj/main.o obj/a/util.o obj/b/util.o obj/other.o -o app_c
./app_c
if [ -n "${CXX:-}" ]; then
    "$CXX" --coverage -O0 -c ../src/shapes.cpp -o obj/shapes.o
    "$CXX" --coverage obj/shapes.o -o app_cxx
    ./app_cxx
fi
