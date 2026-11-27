"""Runnable synthetic example. No external data or dependencies."""

import argparse
import random


def fit(rows, learning_rate, epochs):
    weight = 0.0
    for _ in range(epochs):
        for feature, target in rows:
            weight -= learning_rate * (weight * feature - target) * feature
    return weight


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--learning-rate", type=float, default=1e-3)
    parser.add_argument("--epochs", type=int, default=4)
    parser.add_argument("--seed", type=int, default=17)
    args = parser.parse_args()
    rng = random.Random(args.seed)
    features = [rng.uniform(-1, 1) for _ in range(100)]
    rows = [(feature, feature) for feature in features]
    train, test = rows[:80], rows[80:]
    weight = fit(train, args.learning_rate, args.epochs)
    print(f"runtime learning_rate={args.learning_rate} epochs={args.epochs} seed={args.seed} repeats=1")
    print(f"runtime dataset=SyntheticSignals dataset_version=demo-v1 train_size={len(train)} test_size={len(test)}")
    error = sum((weight * feature - target) ** 2 for feature, target in test) / len(test)
    print(f"test mean_squared_error={error:.6f}")


if __name__ == "__main__":
    main()
