import json
import os

def state_path_for(filepath):
    return filepath + ".state.json"


def load_state(filepath):
    path = state_path_for(filepath)
    if not os.path.exists(filepath):
        return  None
    try:
        with open(path,"r",encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError,OSError):
        return None


def save_state(filepath,state):
    path = state_path_for(filepath)
    tmp_path = path + ".tmp"
    with open(tmp_path,"w",encoding="utf-8") as f:
        json.dump(state,f,indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp_path,path)


def delete_state(filepath):
    path = state_path_for(filepath)
    if os.path.exists(path):
        os.remove(path)