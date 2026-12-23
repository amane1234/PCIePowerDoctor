# PCIePowerDoctor

[English](README.md)

인텔 맥이나 해킨토시에서 CPU 패키지가 깊은 절전 상태(C6, C7, C8…)로 못 내려가게 붙잡고 있는 PCIe 장치를 찾아 주는 도구입니다. 이런 장치가 있으면 배터리가 더 빨리 닳을 수 있습니다.

PCIe 링크가 하나라도 깨어 있으면 CPU 패키지 전체가 깊이 잠들지 못합니다. 흔한 원인은 안 쓰는 카드리더처럼 macOS 드라이버가 없는 장치입니다. 드라이버가 없으니 링크 절전(ASPM)을 켜 줄 곳도 없습니다. 실제로 제 Comet Lake 노트북도 안 쓰는 Realtek RTS525A 카드리더를 떼어내기 전까지는 C3에서 더 내려가지 않았습니다.

정보를 읽기만 하고 시스템 설정은 건드리지 않습니다. kext도 필요 없습니다. 파일은 `--plist`를 붙였을 때만 만듭니다.

## 사용법

Python 3.8 이상이 있어야 합니다. 없다면 `xcode-select --install`로 Xcode 명령줄 도구를 설치하면 같이 깔립니다.

따로 설치할 필요 없이 터미널에 붙여넣으면 바로 실행됩니다.

```bash
curl -fsSL https://raw.githubusercontent.com/amane1234/PCIePowerDoctor/main/pciepowerdoctor.py | python3 -
```

C-state가 실제로 어디까지 내려가는지도 보려면 아래 명령을 쓰세요. 측정하는 동안에는 맥을 만지지 말고 그대로 두세요.

```bash
curl -fsSL https://raw.githubusercontent.com/amane1234/PCIePowerDoctor/main/pciepowerdoctor.py | python3 - --package
```

중간에 암호를 물어보는데, `powermetrics`를 관리자 권한으로 돌려야 하기 때문입니다. 스크립트가 알아서 `powermetrics`만 `sudo`로 실행하니 `python3` 앞에는 `sudo`를 붙이지 마세요.

코드를 먼저 읽어 보고 싶으면 파일로 받아서 실행하면 됩니다.

```bash
curl -fsSLO https://raw.githubusercontent.com/amane1234/PCIePowerDoctor/main/pciepowerdoctor.py
```

```bash
python3 pciepowerdoctor.py --package
```

| 옵션 | 설명 |
|---|---|
| `--package` | `powermetrics`로 패키지 C-state까지 측정 (암호 필요) |
| `--live` | PCI 레지스터에서 현재 상태를 직접 읽음 (아래 설명 참고) |
| `--plist [FILE]` | 시험해 볼 속성을 새 plist 파일로 저장. 기본 위치는 바탕화면의 `config.plist` (아래 설명 참고) |
| `--seconds N` | 측정 시간(초), 기본값 30 |
| `--json` | 결과를 JSON으로 출력 (항상 영어) |
| `--lang ko\|en` | 출력 언어. 지정하지 않으면 터미널 언어(`LANG`)를 따름 |
| `--input FILE` | 지금 쓰는 맥 대신 `ioreg -a -r -c IOPCIDevice` 결과를 저장한 파일을 분석 |

터미널 언어가 한국어면 결과도 한국어로 나옵니다. 영어로 나오면 명령 맨 뒤에 `--lang ko`를 붙이세요.

종료 코드는 의심 장치가 없으면 0, 있으면 1, 오류가 나면 2, Ctrl-C로 중단하면 130입니다.

## 결과 보는 법

| 표시 | 뜻 |
|---|---|
| `SUSPECT` | 링크 양쪽 다 ASPM L1을 지원하는데, 꺼져 있거나 macOS가 설정한 적이 없고 드라이버도 없음 |
| `CHECK` | 드라이버가 있는데도 L1이 꺼져 있거나, 한쪽이 L1을 지원하지 않음 |
| `UNKNOWN` | 드라이버는 있지만 macOS가 ASPM을 설정한 적이 없거나, 필요한 값을 읽을 수 없음 |
| `OK` | L1이 켜져 있음 |

맨 끝에는 뭘 해야 하는지 결론이 나옵니다. `--package`까지 붙여야 정확합니다. C6 이상으로 깊이 내려가고 있다면 `SUSPECT`나 `CHECK`가 나와도 그냥 두면 됩니다.

포트에 뭔가 연결돼 있는데 macOS 장치 목록에 없을 때도 `CHECK`로 나옵니다.

## 레지스터 직접 읽기

기본적으로는 macOS가 알려 주는 값만 보는데, 이 값은 지금 상태와 다를 수 있습니다. `--live`를 붙이면 링크 양쪽의 레지스터를 직접 읽어서 ASPM L1과 L1 substate, LTR(지연 시간 보고)이 지금 켜져 있는지 확실하게 알려 줍니다.

```bash
curl -fsSL https://raw.githubusercontent.com/amane1234/PCIePowerDoctor/main/pciepowerdoctor.py | python3 - --live
```

macOS는 아래 두 가지가 다 있어야 이걸 허용합니다.

- 부트 인자 `debug=0x100`
- 커널 디버깅을 허용하는 SIP 설정: `csr-active-config`의 `0x4` 비트, 또는 복구 모드에서 `csrutil enable --without debug`

둘 다 보안을 낮추는 설정이니 확인이 끝나면 되돌려 놓으세요. 설정이 안 돼 있으면 안내만 띄우고 원래 방식대로 진단합니다. 관리자 권한으로는 짧은 읽기 코드만 실행되고, 레지스터에 쓰는 일은 없습니다.

## SUSPECT가 나왔다면

아래 방법을 한 번에 하나씩만 해 보고, 그때마다 `--package` 결과가 달라졌는지 비교해 보세요.

1. 안 쓰는 장치면 바이오스에서 끄거나 떼어냅니다.
2. 맞는 드라이버가 있으면 설치합니다.
3. 해킨토시라면 OpenCore `config.plist`의 `DeviceProperties`에서, 결과에 나온 장치 경로에 `pci-aspm-default` = `<02000000>`(Data)을 넣습니다. 그러면 macOS가 링크 양쪽의 L1을 켭니다. **장치나 맥이 멈출 수도 있으니** 부팅되는 EFI를 꼭 따로 복사해 두세요.

3번에 넣을 내용을 파일로 받고 싶으면 `--plist`를 붙이세요.

```bash
curl -fsSL https://raw.githubusercontent.com/amane1234/PCIePowerDoctor/main/pciepowerdoctor.py | python3 - --package --plist
```

바탕화면에 `config.plist`가 생깁니다. 같은 이름의 파일이 이미 있으면 덮어쓰지 않고 `config-2.plist`처럼 번호를 붙입니다.

- **완전한 `config.plist`가 아닙니다. EFI에 있는 파일과 바꿔치기하면 부팅이 안 됩니다.** ProperTree 같은 편집기로 두 파일을 열고, `DeviceProperties` > `Add` 아래 항목만 원래 파일에 복사하세요. 원래 파일에 같은 장치 경로가 이미 있으면 그 안에 `pci-aspm-default`만 추가하면 됩니다.
- 첫 번째 장치만 켜져 있습니다. 나머지는 앞에 `#`이 붙어 있어 OpenCore가 건너뜁니다. 다음 장치를 시험할 때 `#`을 지우세요.
- 이미 깊은 절전으로 잘 내려가고 있거나 시험해 볼 장치가 없으면 파일을 만들지 않습니다.

장치 경로는 PCI 루트가 `PciRoot(0x0)`이라고 보고 만듭니다. 노트북이든 데스크톱이든 거의 다 그렇습니다.

## 알아둘 점

- `pci-aspm-default` 값을 보고 판단하는데, macOS 버전에 따라 이 값의 의미가 다릅니다.
  - macOS 14까지는 부팅할 때 하드웨어에서 읽은 값입니다. 그 뒤에 드라이버가 바꿨어도 알 수 없습니다.
  - macOS 15부터는 macOS나 드라이버가 마지막으로 설정한 값입니다. 아무도 설정하지 않았으면 이 값이 아예 없고 바이오스 설정이 그대로 남는데, 바이오스가 어떻게 설정했는지는 IORegistry에 나오지 않습니다.
- 가장 깊은 C-state에 필요할 수 있는 L1 substate(L1.1, L1.2)와 LTR, 드라이버가 장치 전원을 꺼 뒀는지는 `--live`로만 알 수 있습니다.
- `SUSPECT`가 나왔다고 그 장치가 꼭 범인인 건 아닙니다. USB 장치나 오디오, 디스플레이, 소프트웨어 때문에 깊이 못 자는 경우도 있습니다.
- Apple silicon은 지원하지 않습니다.

속성 이름과 동작 방식은 Apple이 공개한 [IOPCIFamily](https://github.com/apple-oss-distributions/IOPCIFamily) 소스를 참고했습니다.

## 테스트

```bash
python3 -m unittest discover -s tests
```

## 라이선스

[MIT](LICENSE)
