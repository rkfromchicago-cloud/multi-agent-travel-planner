"""Smoke test for the shared setup: python main.py"""
from utility.shared import llm, internet_search

if __name__ == "__main__":
    print(llm.invoke("What is machine learning? Explain with example").content)
    print(internet_search.invoke({"query": "Top travel attractions in Vienna"}))
