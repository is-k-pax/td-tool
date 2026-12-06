# Nodo para el componente automap de TouchDesigner (mapeo automatico con MoGe).
# Guarda la profundidad (mm, PNG 16 bit) y los intrinsecos en output/automap/ y los
# devuelve en la respuesta de la API (/history -> /view), para usarlo tambien en remoto.
import os, json, time
import numpy as np
from PIL import Image
import folder_paths

class TDAutomapMoGeExport:
    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {"moge_geometry": ("MOGE_GEOMETRY",),
                             "prefix": ("STRING", {"default": "automap"})}}
    RETURN_TYPES = ()
    FUNCTION = "run"
    OUTPUT_NODE = True
    CATEGORY = "TouchDesigner"

    def run(self, moge_geometry, prefix):
        sub = "automap"
        d = os.path.join(folder_paths.get_output_directory(), sub)
        os.makedirs(d, exist_ok=True)
        z = moge_geometry["depth"][0].float().cpu().numpy()
        valid = np.isfinite(z) & (z > 0)
        mm = np.clip(np.where(valid, z, 0.0) * 1000.0, 0, 65535).astype(np.uint16)
        fd = "%s_depth_mm.png" % prefix
        Image.fromarray(mm).save(os.path.join(d, fd))
        meta = {"w": int(z.shape[1]), "h": int(z.shape[0]), "time": time.time()}
        K = moge_geometry.get("intrinsics", None)
        if K is not None:
            meta["intrinsics"] = K[0].float().cpu().numpy().tolist()
        fm = "%s_meta.json" % prefix
        with open(os.path.join(d, fm), "w") as f:
            json.dump(meta, f)
        files = [{"filename": fd, "subfolder": sub, "type": "output"},
                 {"filename": fm, "subfolder": sub, "type": "output"}]
        return {"ui": {"automap": files}}

NODE_CLASS_MAPPINGS = {"TDAutomapMoGeExport": TDAutomapMoGeExport}
NODE_DISPLAY_NAME_MAPPINGS = {"TDAutomapMoGeExport": "TD Automap MoGe Export"}
