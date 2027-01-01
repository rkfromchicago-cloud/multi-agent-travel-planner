"""Shared setup: env loading, LLM, Tavily and SerpApi tools. Import from here, never from main."""
import os

from dotenv import load_dotenv  # Load environment variables from .env file
import os
load_dotenv()

from utility.observability import setup_tracing
setup_tracing()  # LangSmith tracing, driven by LANGSMITH_* env vars

import json
from typing import Optional
from pydantic import BaseModel, Field
from serpapi import GoogleSearch
from langchain_core.tools import tool
from langchain_tavily import TavilySearch

from langchain_openai import ChatOpenAI


llm=ChatOpenAI(
        model=os.getenv('OPENAI_CHAT_MODEL','gpt-4o-mini'),
        temperature=0.2
    )

tavily_api_key=os.getenv('TAVILY_API_KEY','')

# Every Tavily result is also recorded here so the UI dashboard can show photos and sources,
# even when the search happens inside a nested agent (e.g. the itinerary research agent).
import threading
TAVILY_CAPTURE: list = []
_capture_lock = threading.Lock()

def _record(output):
    if isinstance(output, dict):
        with _capture_lock:
            TAVILY_CAPTURE.append(output)

class CapturingTavilySearch(TavilySearch):
    def _run(self, *args, **kwargs):
        out = super()._run(*args, **kwargs)
        _record(out)
        return out

    async def _arun(self, *args, **kwargs):
        out = await super()._arun(*args, **kwargs)
        _record(out)
        return out

internet_search = CapturingTavilySearch(
    max_results=5,
    topic='general',
    include_images=True,
    include_image_descriptions=True,
    search_depth="advanced"
)

# Accept either spelling of the key name in .env
SERPAPI_KEY = os.getenv('SERPAPI_API_KEY') or os.getenv('SERP_API_KEY')


def _serpapi_error(results):
    """SerpApi reports failures (bad key, bad params) as {'error': ...}. Surface them."""
    if isinstance(results, dict) and results.get('error'):
        return json.dumps({"error": f"SerpApi: {results['error']}"})
    return None


class FlightSearchInput(BaseModel):
    departure_airport: str = Field(..., description="Departure airport code (e.g., 'JFK')")
    arrival_airport: str = Field(..., description="Arrival airport code (e.g., 'LAX')")
    outbound_date: str = Field(..., description="Departure date (YYYY-MM-DD)")
    return_date: Optional[str] = Field(None, description="Return date (YYYY-MM-DD)")
    adults: int = Field(1, description="Number of adults")
    children: int = Field(0, description="Number of children")
    stops: Optional[int] = Field(None, description="0=Any, 1=Nonstop, 2=1 stop or fewer")

@tool(args_schema=FlightSearchInput)
def search_flights(
    departure_airport: str,
    arrival_airport: str,
    outbound_date: str,
    return_date: Optional[str] = None,
    adults: int=1,
    children: int=0,
    stops: Optional[int]=None
)-> str:
    """Search for flights between airports"""
    params = {
        'api_key': SERPAPI_KEY,
        'engine': 'google_flights',
        'departure_id': departure_airport.upper(),
        'arrival_id': arrival_airport.upper(),
        'outbound_date': outbound_date,
        'adults': adults,
        'children': children,
        'currency': 'USD',
        'type': 1 if return_date else 2
    }

    if return_date:
        params['return_date'] = return_date
    if stops is not None:
        params['stops'] = stops
    try:
        results = GoogleSearch(params).get_dict()
        if (err := _serpapi_error(results)):
            return err
        flights = results.get('best_flights', []) + results.get('other_flights', [])

        if not flights:
            return json.dumps({"message": "No flights found"})

        output = []
        for f in flights[:10]:
            output.append({
                "price": f.get("price"),
                "duration_mins": f.get("total_duration"),
                "airline_logo": f.get("airline_logo"),
                "legs": [{
                    "airline": leg.get("airline"),
                    "flight_number": leg.get("flight_number"),
                    "departure": f"{leg.get('departure_airport', {}).get('id')} {leg.get('departure_airport', {}).get('time')}",
                    "arrival": f"{leg.get('arrival_airport', {}).get('id')} {leg.get('arrival_airport', {}).get('time')}",
                    "airline_logo": leg.get("airline_logo")
                } for leg in f.get("flights", [])]
            })

        return json.dumps(output, indent=2)

    except Exception as e:
        return json.dumps({"error": str(e)})


# HOTEL SEARCH TOOL
class HotelSearchInput(BaseModel):
    """Input schema for hotel search."""

    location: str = Field(..., description="Location (e.g., 'New York', 'Paris')")
    check_in_date: str = Field(..., description="Check-in date (YYYY-MM-DD)")
    check_out_date: str = Field(..., description="Check-out date (YYYY-MM-DD)")
    adults: int = Field(1, description="Number of adults")
    children: int = Field(0, description="Number of children")
    rooms: int = Field(1, description="Number of rooms")
    hotel_class: Optional[str] = Field(None, description="Star rating (e.g., '3,4,5')")
    sort_by: int = Field(8, description="3=Price, 8=Rating, 13=Reviews")


@tool(args_schema=HotelSearchInput)
def search_hotels(
    location: str,
    check_in_date: str,
    check_out_date: str,
    adults: int = 1,
    children: int = 0,
    rooms: int = 1,
    hotel_class: Optional[str] = None,
    sort_by: int = 8
) -> str:
    """Search for hotels in a location."""

    params = {
        'api_key': SERPAPI_KEY,
        'engine': 'google_hotels',
        'q': location,
        'check_in_date': check_in_date,
        'check_out_date': check_out_date,
        'adults': adults,
        'children': children,
        'rooms': rooms,
        'sort_by': sort_by,
        'currency': 'USD',
        'hl': 'en',
        'gl': 'us'
    }

    if hotel_class:
        params['hotel_class'] = hotel_class

    try:
        results = GoogleSearch(params).get_dict()
        if (err := _serpapi_error(results)):
            return err
        properties = results.get('properties', [])

        if not properties:
            return json.dumps({"message": "No hotels found"})

        output = []
        for h in properties[:5]:
            output.append({
                "name": h.get("name"),
                "price": h.get("rate_per_night", {}).get("lowest"),
                "rating": h.get("overall_rating"),
                "reviews": h.get("reviews"),
                "stars": h.get("hotel_class"),
                "thumbnail": h.get("images", [{}])[0].get("thumbnail") if h.get("images") else None
            })

        return json.dumps(output, indent=2)

    except Exception as e:
        return json.dumps({"error": str(e)})
