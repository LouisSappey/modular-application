# Optimisation de l'infrastructure : logs JSON → anomalies → recommandations

Pipeline multi-nœuds qui lit `rapport.json` (500 relevés d'infrastructure, un toutes les 30 min
du 01/10/2023 au 11/10/2023) et produit `output.json` au format demandé par l'énoncé.

## Lancer

```bash
uv sync                      # installe les dépendances (pyproject.toml / uv.lock)
cp .env.example .env         # puis renseigner AI_API_KEY et AI_MODEL
uv run python agent.py       # à lancer depuis ce dossier : écrit output.json
```

**Clé API obligatoire** : sans elle le programme s'arrête au démarrage. Dans `.env` :

```bash
AI_API_KEY=ta-cle-api                             # clé du fournisseur choisi dans AI_MODEL
AI_MODEL=google_genai:gemini-3.5-flash-lite       # format "fournisseur:modèle"
```

Avec Gemini (par défaut), la clé se crée gratuitement sur [Google AI Studio](https://aistudio.google.com/apikey).
Pour un autre fournisseur, changer `AI_MODEL` et installer son paquet (ex. `uv add langchain-mistralai`).
Le fichier `.env` est dans `.gitignore` : la clé n'est jamais commitée.

Un lancement fait **un seul appel LLM** (~400 tokens en entrée).

## Architecture

```
START → ingest → detect_anomalies → recommend → build_report → END
         (Python)     (Python)         (LLM)        (Python)
```

| Nœud               | Rôle                                                                                   | LLM ?   |
| ------------------ | -------------------------------------------------------------------------------------- | ------- |
| `ingest`           | Valide chaque relevé (Pydantic), calcule les `insights` et le `service_status_summary` | non     |
| `detect_anomalies` | Compare chaque métrique à un seuil, relève les incidents des services                  | non     |
| `recommend`        | Transforme les anomalies en actions concrètes                                          | **oui** |
| `build_report`     | Assemble le JSON final et le valide contre le schéma de l'énoncé                       | non     |

Chaque nœud lit le state partagé et ne renvoie que les clés qu'il met à jour.

## Choix techniques

- **Python + LangGraph** : l'énoncé demande une solution en plusieurs étapes. LangGraph rend ces
  étapes explicites (un nœud = une fonction testable seule) et permet d'en ajouter une sans toucher
  aux autres.
- **Le LLM uniquement là où il faut raisonner.** Moyennes, maximums et comparaisons à des seuils
  sont du calcul : en Python ils sont exacts, reproductibles et gratuits. Le LLM ne sert qu'à
  proposer des actions, et ne reçoit que le résumé des étapes 1-2 (~400 tokens) au lieu des
  500 relevés bruts (~80 000 tokens).
- **Pydantic** ([schemas.py](schemas.py)) sert trois fois : valider le fichier d'entrée (un relevé
  mal formé échoue dès `ingest`), imposer au LLM le format des recommandations
  (`with_structured_output`), et garantir que `output.json` respecte le schéma avant d'être écrit.
- **`init_chat_model("provider:modèle")`** : le modèle se change dans `.env` sans toucher au code.
  `temperature=0` pour des réponses aussi stables que possible.

## Choix d'interprétation

L'énoncé laisse certains points ouverts. Voici ce qui a été retenu.

**Insights**

- `average_latency_ms` : moyenne sur la période.
- `max_cpu_usage`, `max_memory_usage` : pic sur la période.
- `error_rate` : moyenne sur la période.
- `uptime_seconds` : valeur du dernier relevé, car c'est un compteur.

**Seuils d'anomalie** : valeurs d'alerte courantes en exploitation. Hors pics, les données restent
bien en dessous (CPU moyen à 60 %).

| Métrique                                  | Seuil  |
| ----------------------------------------- | ------ |
| `cpu_usage`, `memory_usage`, `disk_usage` | 85 %   |
| `latency_ms`                              | 250 ms |
| `io_wait`                                 | 10     |
| `error_rate`                              | 0.05   |
| `temperature_celsius`                     | 80 °C  |

**Format des anomalies**

- Une anomalie par métrique, pas une par relevé : `value` est le pic, et la description donne le
  nombre de relevés au-dessus du seuil.
- Sévérité selon l'écart du pic au seuil : `high` à partir de +15 %, `medium` à partir de +5 %,
  `low` en dessous.

**Statut des services**

- `service_status_summary` donne l'**état actuel**, c'est-à-dire le statut de chaque service dans
  le dernier relevé.
- Pour que les incidents passés restent visibles, chaque service passé `offline` (sévérité `high`)
  ou `degraded` (`medium`) donne une anomalie `service_status.<service>`.
- Pour ces anomalies, `value` est le **pourcentage de relevés** dans ce statut. Ce n'est pas une
  durée : un relevé est une photo toutes les 30 min, on ne sait pas ce qui se passe entre deux.

**`timestamp`** : heure de génération du rapport (UTC, ISO 8601).
