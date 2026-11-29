import random

answer = random.randint(1, 100)
tries = 0

print("I'm thinking of a number between 1 and 100.")

while True:
    guess = input("Your guess: ")

    if not guess.isdigit():
        print("Please type a number.")
        continue

    guess = int(guess)
    tries += 1

    if guess < answer:
        print("Higher!")
    elif guess > answer:
        print("Lower!")
    else:
        print(f"Correct! You got it in {tries} tries.")
        break
