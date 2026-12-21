# mediaMaster on Docker Desktop

`test-and-install.cmd` (double-click) builds the image from this project, tests it in a
throwaway container on generated fixtures (never your media), and, only if every test passes,
starts the container `mediamaster` with `J:\` as `/data`. The log is `logs\docker-test.log`;
`logs\docker-test.result` holds the verdict.

After the install: open http://localhost:8642, create your account, and choose
Movies = `/data/Movies`, TV = `/data/TV`, Anime = `/data/Anime`. Optionally add a Mixed folder in Settings.
Click Sort to organize ready files. Typed confirmation starts at 50 files by default.

- Start, stop or remove it in Docker Desktop (Containers > mediamaster), or
  `docker compose -f install\docker-compose.yml up -d` / `down`.
- The database lives in the Docker volume `mediamaster_config`; `down` keeps it,
  `down -v` deletes it.
- To reach the app from other devices, change `127.0.0.1:8642:8642` to `8642:8642` in
  `docker-compose.yml`. `install\.env` holds the container's time zone (and can hold
  `TMDB_API_KEY=`).
