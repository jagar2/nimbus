#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Acquire a single HAADF test image to obtain the scale, then acquire a
tiled HAADF mosaic and store everything (plus parameters) in a single
HDF5 file.

author: @Tara Mishra
"""

import os
import sys
import time
import h5py
import numpy as np
import matplotlib.pyplot as plt
import matplotlib.ticker as ticker

# ------------------------------------------------------------------
ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..',
                                    'microscopeControl'))
sys.path.insert(0, ROOT)

from themis_client import ThemisClient          # noqa: E402
# ------------------------------------------------------------------


def connect_to_server():
    return ThemisClient('192.168.0.24', 7001)


def main():
    # ------------------------- USER PARAMETERS --------------------
    dwell           = 3e-7            # s
    img_shape       = (512, 512)
    offset          = (0, 0)
    magnification   = 5               # not yet used by server
    bounds          = ((-150e-6, 150e-6),     # x-range  [m]
                       (-150e-6, 150e-6))     # y-range  [m]
    n_tiles_x       = 19
    n_tiles_y       = 19
    wait_after_move = 1.0             # s
    outdir          = '/home/distillery/distillery_tara/data_storage/a_lab_scans_2025_05_18/D2_5k_4mm_3s'
    os.makedirs(outdir, exist_ok=True)
    hdf5_path       = os.path.join(outdir, 'haadf_gridscan.hdf5')
    # -------------------------------------------------------------

    client = connect_to_server()

    # --------------- QUICK FRAME  (gets pixel-size) ---------------
    quick = client.get_haadf(dwell, img_shape, offset)
    quick_img       = quick['reply_data'][0]
    pixel_to_m      = quick['reply_data'][1]        # metres / pixel
    # --------------------------------------------------------------
    
    # # ---------------------- GRID – MOSAIC -------------------------
    print('\n*** Starting grid scan ***')
    t0 = time.time()
    mosaic = client.get_haadf_grid_scan(magnification=magnification,
                                        dwell=dwell,
                                        shape=img_shape,
                                        offset=offset,
                                        bounds=bounds,
                                        n_tiles_x=n_tiles_x,
                                        n_tiles_y=n_tiles_y,
                                        wait=wait_after_move)
    print(f'Grid scan finished in {time.time()-t0:.1f} s')
    # # --------------------------------------------------------------

    # # ------------------------ HDF5 SAVE ---------------------------
    print(f'Saving data to {hdf5_path}')
    with h5py.File(hdf5_path, 'w') as f:
    #     # ---- group “single” --------------------------------------
        grp_single = f.create_group('single_frame')
        grp_single.create_dataset('image', data=quick_img, compression='gzip')
        grp_single.attrs['pixel_to_m'] = pixel_to_m
        grp_single.attrs['dwell'] = dwell
        grp_single.attrs['shape'] = img_shape
        grp_single.attrs['offset'] = offset

    #     # ---- group “mosaic” --------------------------------------
        grp_mosaic = f.create_group('mosaic')
        grp_mosaic.create_dataset('image', data=mosaic, compression='gzip')
        grp_mosaic.attrs['pixel_to_m'] = pixel_to_m
        grp_mosaic.attrs['bounds'] = np.array(bounds)
        grp_mosaic.attrs['tiles_x'] = n_tiles_x
        grp_mosaic.attrs['tiles_y'] = n_tiles_y
        grp_mosaic.attrs['dwell']   = dwell
    # # --------------------------------------------------------------

    # # ------------------------ PLOT MOSAIC -------------------------
    fig, ax = plt.subplots(figsize=(8, 8))
    im = ax.imshow(mosaic, cmap='magma')
    ax.set_title('HAADF mosaic')

    # # 1 µm scale bar
    scale_len_m  = 1e-6
    scale_len_px = scale_len_m / pixel_to_m
    bar_x0       = 30
    bar_y0       = mosaic.shape[0] - 30
    ax.plot([bar_x0, bar_x0 + scale_len_px], [bar_y0, bar_y0],
            color='white', lw=3)
    ax.text(bar_x0 + scale_len_px/2, bar_y0 - 10, '1 µm',
            color='white', ha='center', va='bottom')

    ax.xaxis.set_major_formatter(
        ticker.FuncFormatter(lambda x, pos: f'{x*pixel_to_m*1e6:.1f}'))
    ax.yaxis.set_major_formatter(
        ticker.FuncFormatter(lambda y, pos: f'{y*pixel_to_m*1e6:.1f}'))
    ax.set_xlabel('Position (µm)')
    ax.set_ylabel('Position (µm)')

    pdf_path = os.path.join(outdir, 'haadf_mosaic.pdf')
    fig.tight_layout()
    fig.savefig(pdf_path, dpi=300)
    print(f'Mosaic figure saved to {pdf_path}')
    # # --------------------------------------------------------------

    #plt.show()


if __name__ == '__main__':
    main()