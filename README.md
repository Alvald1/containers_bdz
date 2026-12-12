# БДЗ · GitLab CE в Docker Swarm

## Стенд на Proxmox

Стенд выведен из эксплуатации 12 декабря 2026 года. ВМ 171–173 и их диски удалены,
маршруты и публикации Teleport сняты. Ниже сохранена конфигурация на момент сдачи.
Три Swarm Manager размещались по одному на `serv1`, `serv2`, `serv3`.
Их VMID — 171, 172, 173. Cloud.ru используется для S3 state и приватного образа PostgreSQL. Отдельный Terraform root — `terraform-proxmox/`,
ключ в бакете Cloud.ru — `mephi/proxmox-swarm.tfstate`. Автозапуск ВМ
при загрузке гипервизора выключен. Для SSH используются маршруты через
зональные leaf из рабочей копии `bdz_basynya` и публичные ключи гостей,
закреплённые в `ansible/.cache/proxmox-known-hosts`.

Для персонального входа используйте Teleport. Команда `tsh ls role=swarm-manager`
показывает три ВМ. Например, `tsh ssh alvald1@containers-bdz-manager-1` открывает
сессию на ВМ 171. Под этим логином доступен беспарольный `sudo`.

## Развёртывание

Из корня проекта на подготовленном контроллере:

```bash
bash scripts/proxmox-deploy.sh
```

Контроллеру нужны Terraform версии из `.terraform-version`, обе соседние рабочие копии,
их Ansible-окружения и коллекции, доступ к Vault басыни, SSH-ключ и доверенный УЦ Proxmox.
Terraform получает доступ к Proxmox из Ansible Vault басыни. Можно передать
`PROXMOX_VE_API_TOKEN` или `PROXMOX_VE_USERNAME` и `PROXMOX_VE_PASSWORD`.
Доступ к S3 state — через настроенный AWS-профиль или `AWS_ACCESS_KEY_ID` и `AWS_SECRET_ACCESS_KEY`.
На этом контроллере также поддерживается `~/.config/cloudru/terraform-sa` с полями
`login` и `pass`. Скрипт читает их как данные для S3 и реестра.
Фабрика басыни, Vault, базовый образ Ubuntu и HA-мониторинг
должны быть развёрнуты. VMID 171–173, подсети и SSH-маршруты заданы в inventory этого стенда.

Скрипт проверяет свежий план Terraform, подготавливает гостевые ВМ, собирает Swarm,
настраивает HA-хранилище, GitLab, Valkey, Gitaly и мониторинг. Перед первым переносом GitLab
он сохраняет резервную копию на другой ВМ и сверяет контрольные суммы. Инициализация DRBD
возможна только после проверки серийных номеров и чтения всех 32 ГиБ каждого диска.
Изменение и замена существующих ВМ требуют отдельного плана.

Ansible и коллекции устанавливаются на контроллере такими командами.

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r ansible/requirements.txt
(cd ansible && ../.venv/bin/ansible-galaxy collection install -r requirements.yml -p collections)
```

Для действующего стенда команда ниже проверяет план на отсутствие изменений ВМ
и последовательно применяет спецификации сервисов. Образы релиза должны быть
закреплены в манифесте и доступны на всех трёх ВМ. Приёмка на каждом шлюзе Teleport независимо опрашивает GitLab и Grafana.
HTTP-пробы дожидаются ответа и записывают его длительность.
JSONL с измерениями сохраняются в `ansible/.cache/rolling-*/`.

```bash
python3 scripts/check-rollout.py bash scripts/proxmox-deploy.sh --existing
```

При первом заполнении кеша приватному образу PostgreSQL нужны переменные
`AUTH_KEY_ID` и `AUTH_SECRET`. Список образов и digest для linux/amd64
хранится в `ansible/proxmox-images.json`. Образы доставляются на ВМ по SSH.
Пакеты Ubuntu устанавливаются через временный SSH-проброс к зеркалу.

## Доступ

Для браузера откройте [GitLab](https://gitlab.teleport.gribovka.ru) или
[дашборд ресурсов Swarm](https://grafana.teleport.gribovka.ru/d/bdz-swarm).
Дашборд [«Мастера сервисов»](https://grafana.teleport.gribovka.ru/d/bdz-swarm-leaders)
показывает ВМ с текущим лидером Swarm, PostgreSQL, Valkey, etcd и DRBD.
Для Gitaly он показывает primary каждого репозитория по внутреннему ID Praefect.
На шкале «История переключений мастеров» цвет показывает, какая ВМ была лидером в выбранном интервале.
Первая страница входа принадлежит Teleport. Учётной записи `alvald1`
назначена роль `containers-bdz-apps`. После входа в Teleport пройдите
авторизацию в самом приложении (GitLab — `root`, Grafana — `admin`).
Для этих HTTPS-имён на клиенте нужен публичный сертификат учебного
центра сертификации BDZ Teleport Proxy Root CA. В рабочей копии
`bdz_basynya` он лежит в `ansible/vault/teleport-proxy-tls/ca.pem`.

На Mac запустите `scripts/proxmox-copy-password.sh` из корня проекта, чтобы скопировать
в буфер обмена пароль `admin` для публичной HA Grafana. Нужна активная сессия Teleport
под `alvald1`. Аргумент `grafana` явно выбирает тот же сервис.
Команда `scripts/proxmox-copy-password.sh gitlab` копирует первоначальный пароль GitLab.
Для архивной Grafana, доступной через локальный туннель на порту 3000, используйте
`scripts/proxmox-copy-password.sh grafana-archive`.
После смены пароля используйте установленное значение. Для Git по SSH запустите
`bash scripts/proxmox-tunnel.sh` и используйте `git@127.0.0.1` на порту
`2222`. Браузерный доступ работает через публичные шлюзы Teleport.

## Размещение и проверка

Веб-часть GitLab размещается на каждой ВМ. Сессии и очереди
используют Valkey с одним мастером, двумя репликами и тремя Sentinel.
Репозитории на `ha-repositories` хранятся на трёх локальных Gitaly под управлением Praefect.
Общие файлы GitLab используют том DRBD с тремя копиями. Grafana, Loki и
Prometheus прежнего стека работают на владельце этого тома. Alloy также отправляет метрики в три Prometheus басыни и журналы в её Loki по mTLS. На публичном адресе Grafana запросы обслуживает HA-стек басыни. Alloy собирает метрики и логи
на каждом узле. Собственные HAProxy трёх ВМ обслуживают общий адрес
`10.61.100.15`. Teleport использует порт 18080 для GitLab и 13000 для Grafana.

Плейбук `verify.yml` проверяет приложение и репликацию PostgreSQL.
Для проверки всех копий DRBD используйте `ha-storage-verify.yml`. Отдельное
испытание PostgreSQL выполняет `failover.yml`. Порядок переноса и проверки
при выключении ВМ описан в [схеме резервирования](docs/superpowers/specs/2026-12-10-proxmox-gitlab-ha-design.md)
и [инструкции для хранилища](ansible/ha-storage/README.md).

Результаты выключения каждой ВМ, время восстановления приложений и команды
проверки перед обслуживанием приведены в [протоколе испытаний](docs/proxmox-ha-acceptance.md).

Проверка ролей Valkey и порядка обслуживания — в [инструкции Valkey](ansible/valkey/README.md).

Репликация Git-объектов, отдельная БД Praefect и проверка физических SHA описаны в [инструкции Gitaly Cluster](ansible/gitaly-cluster/README.md).
Результаты переноса и выключений ВМ с новым хранилищем приведены в [протоколе приёмки Gitaly](docs/proxmox-gitaly-acceptance.md).

[Сверка с чеклистом и воспроизведение приёмки](docs/proxmox-checklist.md).
