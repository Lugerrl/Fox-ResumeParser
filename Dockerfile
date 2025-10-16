# Use Python 3.8 because spaCy 2.x is built for it
FROM python:3.8-slim

# Build tools for spaCy 2 wheels/extensions
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app

ENV PIP_NO_BUILD_ISOLATION=1

COPY requirements.txt .
RUN pip install --no-cache-dir --upgrade pip \
 && pip install --no-cache-dir -r requirements.txt

# Preload spaCy v2 model + NLTK corpora used by PyResparser
RUN python -m spacy download en_core_web_sm \
 && python -c "import nltk; nltk.download('stopwords'); nltk.download('punkt'); nltk.download('wordnet')"


COPY app ./app

EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
