# 46. KW 09.11 - 15.11
- We had a team meeting dividing the project into different parts and tried to divide it equally.
Started working with M1(Issue #9).
# 47. KW 16.11 - 22.11
- Implemented M1 sensor data validation and conversion using Pydantic.
- Defined reusable training-column groups and feature selection to prevent target leakage.
- Handled inconsistent CSV quoting while preserving observations and embedded commas.
- Added Parquet support following review feedback.
- Added automated tests for validation, missing measurments, CSV and Parquet loading and feature    selection.
- Started working on N1(Issue #15).
# 48. KW 23.11 - 29.11
- Created slides for Sprint Review 1 on the initial deployment line, which we later in the week had a presentation on in uni.
- Implemented N1 Docker Deployment (issue #15) with help from the lecture example and made an initial PR for it, waiting for review. I also did the following for it:
- Added a Dockerfile and Docker Compose configuration in order to start C1 validation service with one commadn,
using locked dependencies from uv.
- Added an optional dataset replay container that waits for the API health check before sending sensor chunks.
- Verified that all 176 existing tests pass in Docker and tested validation, imputation and invalid-input rejection over http.
- Replayed one day of data across the Docker network before image publishing and documented deployment and verification commands.
# 49. KW 30.11 - 06.12
- Merged issue N1 that I worked on last week
- Started working on Issue N8
- Reviewed PR's
# 50. KW 07.12 - 13.12
- Started working on Issue N8, which is about Data Drift
- Created an initial PR draft, but waiting for database to be complete for further testing