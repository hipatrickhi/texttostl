"""A small sample Python script."""


def greet(name: str) -> str:
    return f"Hello, {name}!"


def add(a: int, b: int) -> int:
    return a + b


def main() -> None:
    print(greet("World"))
    print("2 + 3 =", add(2, 3))

    fruits = ["apple", "banana", "cherry"]
    for i, fruit in enumerate(fruits, start=1):
        print(f"{i}. {fruit}")


if __name__ == "__main__":
    main()
