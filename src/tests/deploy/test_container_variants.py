"""Exercise setup and Compose interpolation without a daemon or a real .env."""

import json
import os
from pathlib import Path
import re
import shutil
import subprocess

import pytest


REPO = Path(__file__).resolve().parents[3]


def _run(args, env_file):
    # Isolate interpolation from the developer's provider selection, profile
    # and credentials. The only Docker operations here are version and config.
    env = {k: os.environ[k] for k in ("HOME", "PATH") if k in os.environ}
    env["INFERIA_ENV_FILE"] = str(env_file)
    return subprocess.run(
        args, cwd=REPO, env=env, text=True, check=True, capture_output=True
    ).stdout


@pytest.fixture
def render(tmp_path):
    env_file = tmp_path / "custom.env"
    if not shutil.which("docker"):
        pytest.skip("Docker Compose CLI unavailable")
    try:
        _run(["docker", "compose", "version"], env_file)
    except subprocess.CalledProcessError:
        pytest.skip("Docker Compose CLI unavailable")

    def render_services(settings=""):
        env_file.write_text("POSTGRES_PASSWORD=test-only\n" + settings)
        # Exercise setup's compose wrapper, including any optional overrides.
        output = _run(
            ["bash", "-c", "source ./setup.sh; compose config --format json"],
            env_file,
        )
        return json.loads(output)["services"]

    return render_services


def test_postgres_releases_share_the_original_named_volume(render):
    opt_in = (REPO / "deploy/postgres19.env").read_text()
    for major, settings in ((15, ""), (19, opt_in)):
        db = render(settings)["postgres"]
        assert re.fullmatch(rf"postgres:{major}@sha256:[a-f0-9]{{64}}", db["image"])
        (mount,) = db["volumes"]
        assert mount["type"] == "volume"
        assert mount["source"] == "pgdata"
        assert mount["target"] == db["environment"]["PGDATA"] == "/var/lib/postgresql/data"


def test_setup_keeps_the_optional_qwen4_service(render):
    stack = render("COMPOSE_FILE=docker-compose.yml:deploy/compose.qwen4.yaml\n")
    assert "qwen4" in stack
    assert stack["app"]["environment"]["UPSTREAM_ALLOWED_INTERNAL_HOSTS"] == "qwen4"


def test_released_image_survives_restart_and_upgrade(tmp_path, render):
    settings = tmp_path / "custom.env"
    setup = ["bash", "./setup.sh", "--yes", "--no-up"]
    image = "ghcr.io/inferiaai/inferiallm@sha256:" + "a" * 64
    _run([*setup, "--public-url", "http://localhost:8000", "--image", image], settings)
    # An optional proxy has its own build and leaves the core unchanged.
    with settings.open("a") as output:
        output.write("COMPOSE_PROFILES=envoy\n")
    initial = settings.read_text()
    _run(setup, settings)
    assert settings.read_text() == initial
    updated_image = "registry.example.com:5000/site/app@sha256:" + "f" * 64
    _run([*setup, "--image", updated_image], settings)
    assert sorted(settings.read_text().splitlines()) == sorted(initial.replace(image, updated_image).splitlines())
    # Check direct Compose and setup's explicit -f list independently.
    for args in (
        ["docker", "compose", "--env-file", str(settings), "config", "--format", "json"],
        ["bash", "-c", "source ./setup.sh; compose config --format json"],
    ):
        services = json.loads(_run(args, settings))["services"]
        assert "build" in services["front-envoy"]
        app = services["app"]
        assert app["image"] == updated_image
        assert "build" not in app
        assert all(port["host_ip"] == "127.0.0.1" for port in app["ports"])


@pytest.mark.parametrize(
    "args,setting,error",
    [
        (["--image", "example/app:latest"], "", "immutable"),
        (["--build"], "", "--build"),
        (["--k8s"], "", "--k8s"),
        ([], "INFERIA_BUILD_PLUGINS=hosted", "INFERIA_BUILD_PLUGINS"),
        ([], "INFERIA_BUILD_EXTRAS=k8s", "INFERIA_BUILD_EXTRAS"),
        ([], "INFERIA_WITH_NOSANA=1", "INFERIA_WITH_NOSANA"),
    ],
)
def test_released_image_rejects_conflicts_before_changing_settings(tmp_path, args, setting, error):
    settings = tmp_path / "site.env"
    initial = "INFERIA_APP_IMAGE=example/app@sha256:" + "a" * 64 + "\n" + setting + "\n"
    settings.write_text(initial)
    with pytest.raises(subprocess.CalledProcessError) as failure:
        _run(["bash", "./setup.sh", "--no-up", "--force", *args], settings)
    assert error in failure.value.stderr
    assert settings.read_text() == initial


def test_core_mounts_only_read_only_recipes(render):
    services = render()
    assert set(services) == {"postgres", "redis", "app"}
    assert set(services["postgres"]["environment"]) == {
        "POSTGRES_USER",
        "POSTGRES_PASSWORD",
        "POSTGRES_DB",
        "PGDATA",
    }
    app = services["app"]
    assert {(p["host_ip"], p["target"]) for p in app["ports"]} == {
        ("127.0.0.1", 8000),
        ("127.0.0.1", 8080),
    }
    (recipes,) = [v for v in app["volumes"] if v["type"] == "bind"]
    assert recipes["read_only"] and recipes["source"] == str(REPO / "deploy/recipes")
    assert recipes["target"] == "/etc/inferia/recipes"
    assert app["environment"]["INFERIA_COMPUTE_PROVIDERS"] == "worker"
    assert set(app["networks"]) == {"inferia-net"}
    assert "KUBECONFIG" not in app["environment"]
    assert all(v["source"] != "kind-config" for v in app["volumes"])
    assert "INFERIA_EXTENSIONS" not in app["environment"]
    assert app["build"]["args"] == {
        "INFERIA_BUILD_PLUGINS": "",
        "INFERIA_BUILD_EXTRAS": "",
        "INFERIA_WITH_NOSANA": "0",
    }


@pytest.mark.parametrize("bind", ["192.0.2.12", "::1"])
def test_selecting_an_interface_keeps_admin_private(render, bind):
    app = render(
        f"APP_BIND_ADDRESS={bind}\nAPP_PORT=18000\nHTTP_PORT=18080\n"
        "APP_STOP_GRACE_PERIOD=25s\n"
    )["app"]
    assert {(p["host_ip"], p["published"], p["target"]) for p in app["ports"]} == {
        (bind, "18000", 18000),
        ("127.0.0.1", "18080", 18080),
    }
    assert app["environment"]["APP_PORT"] == "18000"
    assert app["environment"]["HTTP_PORT"] == "18080"
    assert app["stop_grace_period"] == "25s"


@pytest.mark.parametrize(
    "bind,target",
    [
        ("", "127.0.0.1"),
        ("0.0.0.0", "127.0.0.1"),
        ("192.0.2.10", "192.0.2.10"),
        ("::", "[::1]"),
        ("2001:db8::a", "[2001:db8::a]"),
    ],
)
def test_setup_probes_the_published_address_without_a_proxy(tmp_path, bind, target):
    env_file = tmp_path / "settings.env"
    env_file.write_text(f'APP_BIND_ADDRESS="{bind}"\nAPP_PORT=18000\n')
    _run(
        [
            "bash",
            "-c",
            """source ./setup.sh
            load_env_settings
            curl() { printf '%s\\n' "$@" >"$ENV_FILE.probe"; printf '200'; }
            wait_local_health""",
        ],
        env_file,
    )
    arguments = (tmp_path / "settings.env.probe").read_text().splitlines()
    assert arguments[arguments.index("--noproxy") + 1] == "*"
    assert arguments[-1] == f"http://{target}:18000/readyz"


def test_explicit_empty_extensions_survives_interpolation(render):
    app = render("INFERIA_EXTENSIONS=\n")["app"]
    assert app["environment"]["INFERIA_EXTENSIONS"] == ""


def test_nosana_build_can_override_the_legacy_setting(render):
    settings = "INFERIA_WITH_DEPIN=1\nINFERIA_WITH_NOSANA=0\n"
    assert render(settings)["app"]["build"]["args"]["INFERIA_WITH_NOSANA"] == "0"


def test_build_and_runtime_selections_are_independent(render, tmp_path):
    keys = tmp_path / "public-keys"
    keys.touch()
    services = render(
        "COMPOSE_PROFILES=envoy\n"
        "INFERIA_BUILD_EXTRAS=k8s,aws\n"
        "INFERIA_BUILD_PLUGINS=hosted,managed-endpoints\n"
        "INFERIA_WITH_DEPIN=1\n"
        "INFERIA_COMPUTE_PROVIDERS=worker,managed,aws\n"
        "INFERIA_EXTENSIONS=hosted\n"
        "INFERIA_HOSTED_ENABLED=true\n"
        f"INFERIA_SSH_AUTHORIZED_KEYS_FILE={keys}\n"
    )
    assert set(services) == {"postgres", "redis", "app", "front-envoy"}
    app = services["app"]
    assert app["build"]["args"] == {
        "INFERIA_BUILD_EXTRAS": "k8s,aws",
        "INFERIA_BUILD_PLUGINS": "hosted,managed-endpoints",
        "INFERIA_WITH_NOSANA": "1",
    }
    assert app["environment"]["INFERIA_COMPUTE_PROVIDERS"] == "worker,managed,aws"
    assert app["environment"]["INFERIA_EXTENSIONS"] == "hosted"
    assert app["environment"]["INFERIA_HOSTED_ENABLED"] == "true"
    (mount,) = [v for v in app["volumes"]
                if v["type"] == "bind" and v["target"] != "/etc/inferia/recipes"]
    assert mount["read_only"] and mount["source"] == str(keys)


@pytest.mark.parametrize(
    "existing,expected",
    [
        ("", "INFERIA_BUILD_EXTRAS=k8s\nINFERIA_COMPUTE_PROVIDERS=worker,k8s"),
        (
            "INFERIA_BUILD_EXTRAS=aws\nINFERIA_COMPUTE_PROVIDERS=worker,aws\n",
            "INFERIA_BUILD_EXTRAS=aws,k8s\nINFERIA_COMPUTE_PROVIDERS=worker,aws,k8s",
        ),
    ],
)
def test_setup_k8s_preserves_configuration_on_repeated_runs(
    tmp_path, existing, expected
):
    env_file = tmp_path / "custom.env"
    env_file.write_text("INFERIA_EXTENSIONS=\n" + existing)
    for _ in range(2):
        _run(["bash", "setup.sh", "--no-up", "--k8s"], env_file)
        assert env_file.read_text().strip() == "INFERIA_EXTENSIONS=\n" + expected


def test_kind_rebuild_uses_the_same_network_and_private_credentials(tmp_path, render):
    """Prepare a simulated GPU cluster, then resolve both Compose entry points."""
    env_file = tmp_path / "custom.env"
    env_file.write_text("POSTGRES_PASSWORD=test-only\n")
    prepare = """
        source ./setup.sh
        SETUP_K8S=1
        K8S_CLUSTER=gpu
        kind() {
          case "$*" in
            "get clusters") echo gpu ;;
            "get kubeconfig --internal --name gpu") echo sample-credential ;;
            *) return 1 ;;
          esac
        }
        docker() {
          case "$1" in
            ps) echo gpu-control-plane ;;
            *) return 1 ;;
          esac
        }
        compose() {
          [[ "$*" == "run --rm --no-deps -T --entrypoint sh app -ec "* ]]
          [[ "$SEED_KIND_CONFIG" == 1 ]]
          KUBECONFIG="$ENV_FILE.config" sh -ec "${!#}"
        }
        enable_k8s_image
        k8s_prepare
        seed_kind_config
    """
    for _ in range(2):
        output = _run(["bash", "-c", prepare], env_file)
        assert "sample-credential" not in output + env_file.read_text()
        assert env_file.read_text().count("deploy/compose.kind.yaml") == 1
        config = tmp_path / "custom.env.config"
        assert config.read_text().strip() == "sample-credential"
        assert config.stat().st_mode & 0o777 == 0o600

    # Rebuilding with plain Compose bypasses setup.sh's -f arguments.
    plain = json.loads(_run([
        "docker", "compose", "--env-file", str(env_file), "config", "--format", "json",
    ], env_file))
    assert plain["networks"]["kind"]["external"] is True
    assert plain["networks"]["kind"]["name"] == "kind"
    for service in ["postgres", "redis"]:
        assert "kind" not in plain["services"][service]["networks"]
    for init in [False, True]:
        rendered = json.loads(_run([
            "bash", "-c", "source ./setup.sh; " + ("SEED_KIND_CONFIG=1 " if init else "") +
            "compose config --format json",
        ], env_file))
        app = rendered["services"]["app"]
        if not init:
            assert app == plain["services"]["app"]
        assert set(app["networks"]) == {"inferia-net", "kind"}
        env = app["environment"]
        assert env["KUBECONFIG"] == env["K8S_CONFIG_PATH"] == "/home/inferia/.kube/config"
        assert env["K8S_CONTEXT"] == "kind-gpu"
        assert not env.get("UPSTREAM_ALLOWED_INTERNAL_HOSTS")
        assert env["K8S_NODEPORT_HOST"] == "gpu-control-plane"
        assert env["K8S_SERVICE_TYPE"] == "NodePort"
        assert app["build"]["args"]["INFERIA_BUILD_EXTRAS"] == "k8s"
        mount, = [v for v in app["volumes"] if v["source"] == "kind-config"]
        assert mount["target"] == "/home/inferia/.kube"
        assert mount.get("read_only", False) == (not init)


def test_envoy_discovery_uses_controller_port_and_stays_internal(render):
    proxy = render("COMPOSE_PROFILES=envoy\nHTTP_PORT=18080\n")["front-envoy"]
    assert not proxy.get("ports")
    assert Path(proxy["build"]["context"]).resolve() == (REPO / "envoy").resolve()
    sources = (REPO / "envoy/Dockerfile").read_text().splitlines()
    bases = [line for line in sources if line.startswith("FROM ")]
    assert len(bases) == 2 and all("@sha256:" in base for base in bases)
    assert "port_value: 18080" in proxy["command"][-1]
