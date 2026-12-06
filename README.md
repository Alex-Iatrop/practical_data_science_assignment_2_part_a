# practical_data_science_assignment_2_part_a
Greek Website Discovery through Web Crawling
# Greek Website Discovery through Web Crawling

## Practical Data Science – Assignment 2, Part A

MSc in Data Science and Artificial Intelligence  
Athens University of Economics and Business

## Project Overview

The objective of this project is to discover as many Greek
websites as possible through automated web crawling.

The crawler combines hyperlink-based discovery with additional
seeds obtained from the Common Crawl index.

A website is classified as Greek when at least 50% of the
words on its homepage consist entirely of Greek characters.

## Methodology

- Parallel web crawling.
- SQLite database for domain management.
- Domain normalization and duplicate detection.
- Hyperlink extraction and discovery.
- Common Crawl seed extraction.
- Unicode-based Greek language classification.
- Reproducible random sampling and verification.

## Final Results

| Metric | Value |
|---|---:|
| Total crawled domains | 750,104 |
| Accepted Greek domains (N) | 36,058 |
| Random seed | 99999 |
| Sample size (n) | 2,000 |
| Verified Greek domains (k) | 2,000 |
| Sample accuracy | 100.00% |
| Projected Greek domains (P) | 36,058.00 |
| Final Score | 36,058.00 |

## Repository Contents

- `Greek_Website_Crawl.ipynb`: Main notebook.
- `notebook_crawler_worker.py`: Crawler worker implementation.
- `crawler_export/`: Final domain list and crawling results.
- `random_sample.csv`: Random sample with original homepage texts.
- `requirements.txt`: Python dependencies.
- PNG files: Figures used in the analysis and report.

## Installation

Install the required Python packages:

```bash
pip install -r requirements.txt
```

## Execution

Open `Greek_Website_Crawl.ipynb` in Jupyter Notebook
or Visual Studio Code.

To reproduce the final results, use the provided crawling
export and random sample without starting a new crawl
or generating a new export.

## Limitations

Sample verification is based on the original stored homepage
texts rather than new live website visits.

The complete homepage text archive is not included in the
repository due to its size (approximately 4.27 GB).
The homepage texts of all sampled domains are provided.