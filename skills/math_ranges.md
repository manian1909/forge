---
name: math_ranges
description: sums and counts of numbers in a range that are divisible by / multiples of something
triggers: divisible by|multiples? of
---
Work it out with run_python, filtering every number in the range:
sum(x for x in range(a, b + 1) if x % k == 0)
Do not write range(a, b, k): it only gives multiples of k when a itself is a multiple of k. Remember b + 1 so b is included.
