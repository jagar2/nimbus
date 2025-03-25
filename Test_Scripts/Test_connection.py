import zmq
import pickle

def send_traffic(ClientSocket, message):
    ClientSocket.send(pickle.dumps(message))
    response = pickle.loads(ClientSocket.recv())
    return response

host = '192.168.0.24'
port = 7001

context = zmq.Context()
ClientSocket = context.socket(zmq.REQ)
ClientSocket.connect(f"tcp://{host}:{port}")

d = {'type': 'get_stage_pos'}
Response = send_traffic(ClientSocket,d)
print(Response['reply_data'])
