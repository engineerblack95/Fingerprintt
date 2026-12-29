import socket
import time

PORT = 8888

def get_local_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
    except Exception:
        ip = "127.0.0.1"
    finally:
        s.close()
    return ip

while True:
    ip = get_local_ip()
    msg = f"DJANGO_IP={ip}".encode()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    try:
        sock.sendto(msg, ("255.255.255.255", PORT))
    except Exception as e:
        print("Broadcast error:", e)
    sock.close()
    print("Broadcasting:", msg.decode())
    time.sleep(2)