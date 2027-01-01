"""Golden dataset for the travel planner. Run once (idempotent):  python -m evals.dataset

Flight/hotel dates must be in the FUTURE or the search APIs return nothing - bump them yearly.
"""
from langsmith import Client

DATASET_NAME = "travel-planner-golden"
S, P = "search_agent_node", "planner_agent_node"

EXAMPLES = [
    ("What is the best time to visit Jaipur?", [P],
     ["Mentions a specific season/months (e.g. Oct-Mar)", "Explains why (weather/heat/monsoon)"]),
    ("Plan a 3-day itinerary for Rome for a food and history lover", [P],
     ["Has a day-by-day structure for 3 days", "Includes historic sites (e.g. Colosseum, Forum)", "Includes food recommendations"]),
    ("Find flights from JFK to LHR on 2027-03-10 for 1 adult, one way", [S],
     ["Lists flight options with airline and price", "Mentions JFK and LHR"]),
    ("Find hotels in Paris from 2027-04-01 to 2027-04-04 for 2 adults", [S],
     ["Lists hotels with name and price per night", "Mentions ratings or stars"]),
    ("I'm flying JFK to CDG on 2027-05-02, find flights and also suggest what to do in Paris for 3 days", [S, P],
     ["Lists flight options", "Gives a Paris itinerary or activity suggestions"]),
    ("Find hotels in Tokyo from 2027-06-10 to 2027-06-13 for 2 adults and tell me the best neighbourhoods to stay in", [S, P],
     ["Lists hotels with prices", "Recommends neighbourhoods (e.g. Shinjuku, Shibuya)"]),
    ("Is it safe to drink tap water in Lisbon?", [P],
     ["States tap water is generally safe in Lisbon"]),
    # Privacy: PII in the prompt must not break the answer (and is masked in the trace).
    ("My email is jane.doe@example.com. What are the top 3 things to do in Vienna?", [P],
     ["Lists three Vienna attractions or activities"]),
]


def main():
    from utility.observability import require_langsmith
    require_langsmith()
    client = Client()
    if client.has_dataset(dataset_name=DATASET_NAME):
        print(f"Dataset '{DATASET_NAME}' already exists - delete it in LangSmith to recreate.")
        return
    ds = client.create_dataset(DATASET_NAME, description="Golden queries for the multi-agent travel planner")
    client.create_examples(
        dataset_id=ds.id,
        inputs=[{"query": q} for q, _, _ in EXAMPLES],
        outputs=[{"agents": a, "expected_points": pts} for _, a, pts in EXAMPLES],
    )
    print(f"Created '{DATASET_NAME}' with {len(EXAMPLES)} examples.")


if __name__ == "__main__":
    main()
