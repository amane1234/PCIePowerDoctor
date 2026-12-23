# PCIePowerDoctor

[English](README.md)

인텔 맥이나 해킨토시가 깊은 패키지 C-state(C6 이하)로 들어가지 못하게 막아 배터리를 소모시킬 수 있는 PCIe 장치를 찾습니다.

PCIe 링크 하나가 깨어 있으면 프로세서 패키지 전체가 깨어 있게 됩니다. 쓰지 않는 카드리더처럼 macOS 드라이버가 없는 장치가 대표적인 원인입니다. 링크 절전(ASPM)을 켜 줄 주체가 없기 때문입니다. 실제로 제 Comet Lake 노트북은 쓰지 않는 Realtek RTS525A 카드리더를 제거하기 전에는 C3보다 깊이 들어가지 못했습니다.

이 도구는 읽기만 합니다. 커널 확장이나 부트 인자가 필요 없고, 아무것도 바꾸지 않습니다.

## 사용법

Python 3.8 이상이 필요합니다. Xcode 명령줄 도구(`xcode-select --install`)에 포함되어 있습니다.

설치 없이 바로 실행할 수 있습니다.

```bash
curl -fsSL https://raw.githubusercontent.com/amane1234/PCIePowerDoctor/main/pciepowerdoctor.py | python3 -
```

패키지가 어느 C-state까지 들어가는지도 재려면, 맥을 쓰지 않는 상태로 두고 실행하세요.

```bash
curl -fsSL https://raw.githubusercontent.com/amane1234/PCIePowerDoctor/main/pciepowerdoctor.py | python3 - --package
```

`powermetrics`에 관리자 권한이 필요해서 암호를 묻습니다. 권한은 `powermetrics`에만 쓰이므로 `python3` 앞에 `sudo`를 붙이지 마세요.

내용을 먼저 확인하고 싶다면 파일로 받은 뒤 실행하세요.

```bash
curl -fsSLO https://raw.githubusercontent.com/amane1234/PCIePowerDoctor/main/pciepowerdoctor.py
```

```bash
python3 pciepowerdoctor.py --package
```

| 옵션 | 설명 |
|---|---|
| `--package` | `powermetrics`로 패키지 C-state를 측정합니다(암호를 묻습니다) |
| `--seconds N` | 측정 시간. 기본값은 30초입니다 |
| `--json` | 결과를 JSON으로 출력합니다 |
| `--input FILE` | 이 맥 대신, 저장해 둔 `ioreg -a -r -c IOPCIDevice` 결과를 읽습니다 |

종료 코드는 의심 장치가 없으면 0, 하나라도 있으면 1, 오류가 나면 2입니다.

## 판정

| 판정 | 뜻 |
|---|---|
| `SUSPECT` | 링크 양쪽이 ASPM L1을 지원하지만 꺼져 있거나 macOS가 설정한 적이 없고, 장치에 드라이버도 없습니다 |
| `CHECK` | 드라이버가 있는데도 L1이 꺼져 있거나, 한쪽이 L1을 지원하지 않습니다 |
| `UNKNOWN` | 드라이버는 있지만 macOS가 ASPM을 설정한 적이 없거나, 필요한 값이 없습니다 |
| `OK` | L1이 켜져 있습니다 |

## 의심 장치가 나왔을 때

한 번에 하나씩 시도하고, 전후의 `--package` 결과를 비교하세요.

1. 필요 없는 장치라면 펌웨어 설정에서 끄거나 제거합니다.
2. 드라이버가 있다면 설치합니다.
3. 해킨토시라면 OpenCore `config.plist`의 `DeviceProperties`에서, 출력된 장치 경로에 `pci-aspm-default` = `<02000000>`(Data)을 추가합니다. 그러면 macOS가 링크 양쪽의 L1을 켭니다. **장치나 맥이 멈출 수 있으니** 부팅 가능한 EFI 사본을 준비하세요.

장치 경로는 PCI 루트가 `PciRoot(0x0)`이라고 가정합니다. 거의 모든 노트북과 데스크톱이 그렇습니다.

## 한계

- `pci-aspm-default` 속성으로 판단하는데, 이 속성의 뜻은 macOS 버전에 따라 다릅니다.
  - macOS 14까지는 부팅 때 읽은 하드웨어 값입니다. 그 뒤에 드라이버가 바꿨을 수 있습니다.
  - macOS 15부터는 macOS나 드라이버가 마지막으로 설정한 값입니다. 설정한 적이 없으면 속성이 없고 펌웨어 설정이 그대로 남는데, 그 값은 레지스트리에 나오지 않습니다.
- 가장 깊은 상태에 필요할 수 있는 L1 하위 상태(L1.1, L1.2)와, 드라이버가 장치 전원을 껐는지는 알 수 없습니다.
- 의심 장치는 단서일 뿐 증거가 아닙니다. USB 장치, 오디오, 디스플레이, 소프트웨어도 패키지를 깨어 있게 합니다.
- Apple silicon은 지원하지 않습니다.

속성 이름과 규칙은 Apple이 공개한 [IOPCIFamily](https://github.com/apple-oss-distributions/IOPCIFamily) 소스를 따랐습니다.

## 시험

```bash
python3 -m unittest discover -s tests
```

## 라이선스

[MIT](LICENSE)
