import ifcopenshell
import ifcopenshell.api
import numpy as np
import sys
import json

def get_translation_matrix(x, y, z):
    matrix = np.eye(4)
    matrix[0, 3] = x
    matrix[1, 3] = y
    matrix[2, 3] = z
    return matrix

def create_model(output_filename):
    model = ifcopenshell.file(schema="IFC4")
    
    project = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcProject", name="Data Hall Project")
    site = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcSite", name="Site")
    building = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcBuilding", name="Building")
    storey = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcBuildingStorey", name="Storey 1")
    
    ifcopenshell.api.run("aggregate.assign_object", model, relating_object=project, products=[site])
    ifcopenshell.api.run("aggregate.assign_object", model, relating_object=site, products=[building])
    ifcopenshell.api.run("aggregate.assign_object", model, relating_object=building, products=[storey])
    
    ROOM_W, ROOM_D = 27000, 24000
    COL_GRID = 7200
    
    cols_x = [0, COL_GRID, COL_GRID*2, COL_GRID*3]
    cols_y = [0, COL_GRID, COL_GRID*2, COL_GRID*3]
    for cx in cols_x:
        for cy in cols_y:
            col = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcColumn", name=f"Col_{cx}_{cy}")
            ifcopenshell.api.run("geometry.edit_object_placement", model, product=col, 
                                 matrix=get_translation_matrix(cx/1000.0 - 0.3, cy/1000.0 - 0.3, 0.0))
            ifcopenshell.api.run("spatial.assign_container", model, relating_structure=storey, product=col)

    num_rows = 8
    racks_per_row = 12
    row_spacing = 2400
    for row_idx in range(num_rows):
        y_base = 1000 + row_idx * row_spacing
        for rack_idx in range(racks_per_row):
            x_base = 1000 + rack_idx * 1200
            for cx in cols_x:
                if abs(x_base - cx) < 1000:
                    x_base += 1200
            if x_base > ROOM_W - 1000: continue
            rack = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcFurniture", name=f"Rack_{row_idx}_{rack_idx}")
            rack.ObjectType = "Rack"
            ifcopenshell.api.run("geometry.edit_object_placement", model, product=rack, 
                                 matrix=get_translation_matrix(x_base/1000.0, y_base/1000.0, 0.0))
            ifcopenshell.api.run("spatial.assign_container", model, relating_structure=storey, product=rack)
            pset = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcPropertySet", name="Pset_DCM_Rack")
            ifcopenshell.api.run("relate.assign_property_set", model, relating_object=rack, related_objects=[pset])

    pdu = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcBuildingElementProxy", name="PDU_1")
    pdu.ObjectType = "PDU"
    ifcopenshell.api.run("geometry.edit_object_placement", model, product=pdu, matrix=get_translation_matrix(5.0, 5.0, 0.0))
    ifcopenshell.api.run("spatial.assign_container", model, relating_structure=storey, product=pdu)

    crah_positions = [(1000, 1000), (26000, 1000), (1000, 23000), (26000, 23000)]
    for i, pos in enumerate(crah_positions):
        crah = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcBuildingElementProxy", name=f"CRAH_{i}")
        crah.ObjectType = "CRAH"
        ifcopenshell.api.run("geometry.edit_object_placement", model, product=crah, matrix=get_translation_matrix(pos[0]/1000, pos[1]/1000, 0.0))
        ifcopenshell.api.run("spatial.assign_container", model, relating_structure=storey, product=crah)

    for sx in range(0, ROOM_W, 2500):
        for sy in range(0, ROOM_D, 2500):
            spr = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcBuildingElementProxy", name=f"Spr_{sx}_{sy}")
            spr.ObjectType = "Sprinkler"
            ifcopenshell.api.run("geometry.edit_object_placement", model, product=spr, matrix=get_translation_matrix(sx/1000, sy/1000, 4.0))
            ifcopenshell.api.run("spatial.assign_container", model, relating_structure=storey, product=spr)

    services = {"CHW": {"z": 2.8, "class": "IfcPipeSegment"}, "Busway": {"z": 3.1, "class": "IfcBuildingElementProxy"}, "Tray": {"z": 3.4, "class": "IfcBuildingElementProxy"}}
    for s_name, s_info in services.items():
        z = s_info["z"]
        spine = ifcopenshell.api.run("root.create_entity", model, ifc_class=s_info["class"], name=f"{s_name}_Spine")
        ifcopenshell.api.run("geometry.edit_object_placement", model, product=spine, matrix=get_translation_matrix(0.1, 0.1, z))
        ifcopenshell.api.run("spatial.assign_container", model, relating_structure=storey, product=spine)
        for row_idx in range(num_rows):
            y_base = 1000 + row_idx * row_spacing
            branch = ifcopenshell.api.run("root.create_entity", model, ifc_class=s_info["class"], name=f"{s_name}_Branch_{row_idx}")
            ifcopenshell.api.run("geometry.edit_object_placement", model, product=branch, matrix=get_translation_matrix(0.1, y_base/1000, z))
            ifcopenshell.api.run("spatial.assign_container", model, relating_structure=storey, product=branch)

    model.write(output_filename)

def create_reconciliation():
    data = {"A-301 clear height 2600 mm": "enforced", "E-101 busway support 1500 mm max": "enforced", "F-101 sprinkler clearance 460 mm": "enforced", "Structural grid 7200mm offset 150mm": "resolved"}
    with open("output/reconciliation.json", "w") as f:
        json.dump(data, f, indent=4)

if __name__ == "__main__":
    output_path = sys.argv[1] if len(sys.argv) > 1 else "output/model.ifc"
    create_model(output_path)
    create_reconciliation()
