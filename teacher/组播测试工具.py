import argparse
import socket
import struct
import time


def run_sender(group: str, port: int, local_ip: str, ttl: int):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, struct.pack("b", ttl))
    if local_ip:
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(local_ip))
    print(f"[发送端] 正在向组播 {group}:{port} (绑定网卡 {local_ip or '默认'}) 发送心跳包...")
    print("请在任意学生机运行收包端，或按 Ctrl+C 停止。\n")
    seq = 1
    try:
        while True:
            msg = f"HDCAST_PING seq={seq} ts={time.time():.3f}".encode("utf-8")
            sock.sendto(msg, (group, port))
            if seq % 5 == 1:
                print(f"已发送 #{seq} -> {group}:{port}")
            seq += 1
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        sock.close()


def run_receiver(group: str, port: int, local_ip: str):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("", port))
    iface = socket.inet_aton(local_ip) if local_ip else struct.pack("=I", socket.INADDR_ANY)
    mreq = socket.inet_aton(group) + iface
    sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
    sock.settimeout(5.0)
    print(f"[接收端] 正在监听组播 {group}:{port} ...")
    try:
        while True:
            try:
                data, addr = sock.recvfrom(2048)
                print(f"[成功收到组播包] 来自 {addr[0]}:{addr[1]} -> {data.decode('utf-8', errors='replace')}")
            except socket.timeout:
                print("[等待超时] 5秒内未收到组播包，请检查防火墙或交换机是否拦截该组播段。")
    except KeyboardInterrupt:
        pass
    finally:
        sock.close()


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="局域网 UDP 组播连通性测试工具")
    p.add_argument("mode", choices=["send", "recv"])
    p.add_argument("--group", default="239.255.10.10")
    p.add_argument("--port", type=int, default=12340)
    p.add_argument("--iface", default="")
    p.add_argument("--ttl", type=int, default=4)
    args = p.parse_args()
    if args.mode == "send":
        run_sender(args.group, args.port, args.iface, args.ttl)
    else:
        run_receiver(args.group, args.port, args.iface)
