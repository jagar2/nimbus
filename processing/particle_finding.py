"""
Buit by: Tara Mishra
tpmishra@lbl.gov
Current capabilties for particle finding include:
- Adaptive thresholding"""
import cv2
import numpy as np
from scipy.ndimage import center_of_mass

class ParticleFinding:
    def __init__(self, image_array):
        if not isinstance(image_array, np.ndarray):
            raise ValueError("Input must be a NumPy array.")
        
        if len(image_array.shape) != 2:
            raise ValueError("Input image must be a grayscale image.")
        
        self.image = image_array

    def adaptive_thresholding(self, max_value=255, adaptive_method=cv2.ADAPTIVE_THRESH_MEAN_C,
                              threshold_type=cv2.THRESH_BINARY, block_size=11, C=2):
        if block_size % 2 == 0 or block_size < 3:
            raise ValueError("block_size must be an odd number and greater than or equal to 3.")

        thresholded_image = cv2.adaptiveThreshold(
            self.image, max_value, adaptive_method, threshold_type, block_size, C
        )

        return thresholded_image

    def find_centers_of_mass(self, thresholded_image):
        """
        Find the center of mass for each particle in the thresholded image.

        Parameters:
        - thresholded_image: The binary image obtained after thresholding.

        Returns:
        - centers_of_mass: A list of tuples representing the (x, y) coordinates of the center of mass for each particle.
        """
        # Label connected components
        num_labels, labels_im = cv2.connectedComponents(thresholded_image)

        centers_of_mass = []
        for label in range(1, num_labels):  # Skip the background label 0
            # Create a mask for the current label
            mask = labels_im == label
            
            # Calculate the center of mass
            center = center_of_mass(mask)
            centers_of_mass.append(center)

        return centers_of_mass

# Example usage:
# Assuming `image_array` is a NumPy array representing a grayscale image
# particle_finder = ParticleFinding(image_array)
# thresholded_image = particle_finder.adaptive_thresholding()
# centers_of_mass = particle_finder.find_centers_of_mass(thresholded_image)
# print("Centers of Mass:", centers_of_mass)