# Gitaly Cluster на Proxmox

Стек Swarm `bdzrepo` обслуживает виртуальное хранилище `ha-repositories`. На каждой из ВМ 171–173 постоянно работают отдельный Gitaly с локальными данными в `/srv/bdz/git-replicas/gitaly/data` и один экземпляр Praefect. Фактор репликации — 3. Для этого учебного стенда согласовано размещение рядом с Rails. Документация GitLab рекомендует отдельные машины для Praefect.

Клиенты получают сервисный IPv4 VIP Praefect из сети `bdz_backend`. Praefect разрешает IPv4 VIP каждого Gitaly при reconfigure. Изменение VIP Gitaly учитывается при повторном применении плейбука. Задания `ReplicateRepository` для переноса со старого хранилища достигают исходного Gitaly через внутренний прокси `postgres:8075`. Приватный VIP прокси PostgreSQL включён в таблицу имён клиентов, чтобы возврат гостя не зависел от прогрева Docker DNS. Порты Praefect и Gitaly доступны внутри сетей стека.

Метаданные хранятся в отдельной БД `praefect_production` существующего Patroni. Владелец — непривилегированная роль `praefect`. PostgreSQL принимает её SCRAM-подключения только к этой БД из сети действующего прокси. Swarm-секреты `bdzrepo_database`, `bdzrepo_internal`, `bdzrepo_external` и `bdzrepo_shell` используются для соответствующих соединений и GitLab Shell. При перемещении текущего проекта Git-объекты остаются на локальных дисках Gitaly. Вложения GitLab, Grafana, Loki и Prometheus по-прежнему используют реплицируемый том DRBD.

## Развёртывание

Команды выполняются из `ansible/`. Операции с БД и рабочими клиентами выполняйте в согласованное окно. До переноса сохраните актуальную резервную копию штатным GitLab Backup и проверьте восстановление веток на том же госте.

```bash
../.venv/bin/ansible-playbook -i proxmox-inventory.yml proxmox-gitaly-stage.yml
../.venv/bin/ansible-playbook -i proxmox-inventory.yml proxmox-praefect-db.yml
python3 ../scripts/praefect-pg-rollout.py
../.venv/bin/ansible-playbook -i proxmox-inventory.yml proxmox-praefect-bootstrap.yml
../.venv/bin/ansible-playbook -i proxmox-inventory.yml proxmox-gitaly-stage.yml -e '{"praefect_db_ready":true}'
../.venv/bin/ansible-playbook -i proxmox-inventory.yml proxmox-gitaly-clients.yml
```

Скрипт подготовки доступа к БД сохраняет образ PostgreSQL и добавляет одно узкое правило к его штатному entrypoint. Он меняет по одной standby, ждёт восстановления обеих streaming standby и перед обновлением прежней primary выполняет плановый switchover. Плейбук bootstrap использует одноразовое задание для создания роли и БД. Постоянные сервисы Praefect получают только пароль владельца своей БД. Схема мигрируется на одном deploy-узле, после чего каждый экземпляр проверяет соединения со всеми Gitaly, работу дисков, чтение и запись метаданных.

Существующие проекты переносите через `POST /projects/:id/repository_storage_moves`, дождитесь состояния `finished` и проверьте storage проекта. Создание пустых репозиториев и простое копирование каталогов Git не переносят метаданные Praefect. Для будущих проектов через API GitLab установлен и перечитан `repository_storages_weighted`: `ha-repositories=100`, `default=0`. Старое хранилище `default` сохранено как адрес для обратного штатного переноса в случае необходимости.

## Проверка

```bash
../.venv/bin/ansible-playbook -i proxmox-inventory.yml proxmox-praefect-verify.yml
cd ..
python3 scripts/ha-checks/repository-copies.py 1 2 3
```

Вторая команда сравнивает поколение репозитория в Praefect с поколением каждой указанной физической копии и напрямую сверяет SHA ветки `ha-proof` на каждом Gitaly. Для испытания с потерей одной ВМ у сценария `scripts/ha-checks/power-drill.py` есть параметр `--gitaly`. Он добавляет проверки физических копий и журнал чтения Git через пользовательский SSH-туннель. Перед следующим отключением дождитесь трёх актуальных копий Git, восстановления DRBD, кворума и всех веб-реплик.

Из-за асинхронных операций Praefect успешная приёмка подтверждает сохранность конкретных записанных SHA. Это не гарантия нулевой потери данных при любом аварийном сценарии.

## Рабочие конфиги на Proxmox

Идентификаторы Omnibus на каждом госте хранятся в зашифрованном томе
`/run/bdzprivate/config/omnibus`. Rails, Gitaly и Praefect собирают конфиги
с паролями и токенами на tmpfs. Docker запускается после открытия тома.
Закреплённый omnibus-ctl очищает каталог Chef перед reconfigure. Стартовый
скрипт проверяет точный вызов в поставляемой версии и адаптирует очистку
для tmpfs, сохраняя точку монтирования. При смене образа проверяйте этот вызов.

У прежнего `default` Gitaly используется тот же способ. Его заменённые файлы
сохранены на DRBD в `/srv/bdz-ha/gitlab/private-archives/`. Архив GnuPG
проверен обратным чтением и открывается исходным секретом `bdz_gitaly_auth`.
Репозитории и AOF остаются на прежних дисках.
