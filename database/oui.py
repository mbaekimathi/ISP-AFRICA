"""Vendor labels for MAC prefixes seen on customer LANs.

A curated table of common OUIs — anything unrecognized returns "" and the
UI keeps its "Unknown device" fallback, which is more honest than a wrong
label. Locally administered (randomized) addresses get "Private MAC".
"""

OUI = {
    # Phones, tablets, laptops
    "F01898": "Apple", "A483E7": "Apple", "3C22FB": "Apple", "8C8590": "Apple",
    "A0999B": "Apple", "40CBC0": "Apple", "BC52B7": "Apple", "703EAC": "Apple",
    "8863DF": "Apple", "9803D8": "Apple", "34E2FD": "Apple", "48D705": "Apple",
    "78FD94": "Apple", "DC2B61": "Apple", "F0DBF8": "Apple", "68967B": "Apple",
    "040CCE": "Apple", "D81D72": "Apple", "58B035": "Apple", "C82A14": "Apple",
    "E8B2AC": "Apple", "84788B": "Apple", "B88D12": "Apple", "147DDA": "Apple",
    "8CF5A3": "Samsung", "78521A": "Samsung", "EC1F72": "Samsung", "30CDA7": "Samsung",
    "503237": "Samsung", "D022BE": "Samsung", "E8508B": "Samsung", "3423BA": "Samsung",
    "8425DB": "Samsung", "40B076": "Samsung", "C8BA94": "Samsung", "101DC0": "Samsung",
    "5C0A5B": "Samsung", "90187C": "Samsung", "78F7BE": "Samsung", "B479A7": "Samsung",
    "68EBAE": "Samsung", "94350A": "Samsung", "84A466": "Samsung", "6C2F2C": "Samsung",
    "F025B7": "Samsung", "AC3613": "Samsung", "38AA3C": "Samsung", "88329B": "Samsung",
    "CC07AB": "Samsung", "A87C01": "Samsung",
    "64CC2E": "Xiaomi", "7802F8": "Xiaomi", "F0B429": "Xiaomi", "34CE00": "Xiaomi",
    "9C99A0": "Xiaomi", "7C1DD9": "Xiaomi", "F8A45F": "Xiaomi", "0C1DAF": "Xiaomi",
    "508F4C": "Xiaomi", "286C07": "Xiaomi", "584498": "Xiaomi", "98FAE3": "Xiaomi",
    "883FD3": "Huawei", "F02FA7": "Huawei", "4846FB": "Huawei", "20F3A3": "Huawei",
    "ACE2D3": "Huawei", "00E0FC": "Huawei", "346BD3": "Huawei", "4C1FCC": "Huawei",
    "70A8E3": "Huawei", "CCA223": "Huawei", "84A9C4": "Huawei",
    "546009": "Google", "3C5AB4": "Google", "F4F5D8": "Google", "A47733": "Google",
    "DAA119": "Google", "F4032A": "Google",
    "6854FD": "Amazon", "747548": "Amazon", "6837E9": "Amazon", "44650D": "Amazon",
    "00155D": "Microsoft", "7C1E52": "Microsoft", "6045BD": "Microsoft",
    "281878": "Microsoft", "985FD3": "Microsoft",
    "B827EB": "Raspberry Pi", "DCA632": "Raspberry Pi", "E45F01": "Raspberry Pi",
    # Routers, CPEs, radios
    "50C7BF": "TP-Link", "A42BB0": "TP-Link", "B0BE76": "TP-Link", "30B5C2": "TP-Link",
    "5C63BF": "TP-Link", "1CFA68": "TP-Link", "EC086B": "TP-Link", "50D4F7": "TP-Link",
    "98DAC4": "TP-Link", "18D6C7": "TP-Link", "984827": "TP-Link", "3C52A1": "TP-Link",
    "6032B1": "TP-Link", "B09575": "TP-Link", "E894F6": "TP-Link", "AC84C6": "TP-Link",
    "F8D111": "TP-Link", "A842A1": "TP-Link", "14CF92": "TP-Link", "D46E0E": "TP-Link",
    "B4B024": "TP-Link", "002719": "TP-Link", "C025E9": "TP-Link", "9CA615": "TP-Link",
    "1027F5": "TP-Link",
    "C83A35": "Tenda", "D83214": "Tenda", "B0DFC1": "Tenda", "502B73": "Tenda",
    "0495E6": "Tenda",
    "00055D": "D-Link", "000D88": "D-Link", "14D64D": "D-Link", "78542E": "D-Link",
    "C8BE19": "D-Link", "F07D68": "D-Link",
    "D0EA11": "MikroTik", "488F5A": "MikroTik", "744D28": "MikroTik", "D401C3": "MikroTik",
    "E48D8C": "MikroTik", "6C3B6B": "MikroTik", "2CC81B": "MikroTik", "B869F4": "MikroTik",
    "085531": "MikroTik", "DC2C6E": "MikroTik", "C4AD34": "MikroTik", "789A20": "MikroTik",
    "18FD74": "MikroTik", "CC2DE0": "MikroTik", "64D154": "MikroTik", "000C42": "MikroTik",
    "4C5E0C": "MikroTik", "D4CA6D": "MikroTik", "48A98A": "MikroTik",
    "245A4C": "Ubiquiti", "F09FC2": "Ubiquiti", "74ACB9": "Ubiquiti", "DC9FDB": "Ubiquiti",
    "788A20": "Ubiquiti", "687251": "Ubiquiti", "B4FBE4": "Ubiquiti", "0418D6": "Ubiquiti",
    "24A43C": "Ubiquiti", "44D9E7": "Ubiquiti", "E063DA": "Ubiquiti", "FCECDA": "Ubiquiti",
    "18E829": "Ubiquiti", "802AA8": "Ubiquiti", "002722": "Ubiquiti", "70A741": "Ubiquiti",
    "000456": "Cambium",
    "344B50": "ZTE", "E01954": "ZTE", "0015EB": "ZTE", "98F537": "ZTE", "D87495": "ZTE",
    "00A0C5": "Zyxel", "B0B2DC": "Zyxel",
    "A021B7": "Netgear", "00146C": "Netgear", "001B2F": "Netgear", "001E2A": "Netgear",
    "001F33": "Netgear",
    "002618": "ASUS", "2CFDA1": "ASUS", "AC9E17": "ASUS", "D017C2": "ASUS",
    "E0CB4E": "ASUS", "F832E4": "ASUS", "FCAA14": "ASUS",
    # NICs and embedded radios
    "8C8D28": "Intel", "A4C3F0": "Intel", "001B77": "Intel", "6805CA": "Intel",
    "7C5CF8": "Intel", "9CB6D0": "Intel", "0024D7": "Intel", "ACED5C": "Intel",
    "B46BFC": "Intel", "3CF011": "Intel",
    "00E04C": "Realtek", "000C43": "MediaTek", "00037F": "Atheros",
    "246F28": "Espressif", "30AEA4": "Espressif", "3C71BF": "Espressif",
    "84CCA8": "Espressif", "A4CF12": "Espressif", "B4E62D": "Espressif",
    "ECFABC": "Espressif", "84F703": "Espressif", "8CAAB5": "Espressif",
}


def vendor_for(mac):
    """Vendor name for a MAC's OUI, "Private MAC" for randomized addresses, "" otherwise."""
    key = "".join(ch for ch in (mac or "") if ch in "0123456789abcdefABCDEF").upper()
    if len(key) < 6:
        return ""
    if int(key[1], 16) & 0x2:
        return "Private MAC"
    return OUI.get(key[:6], "")
